"""Report derived from the contract: aggregate `TrialResult`s per harness x model pair, render Markdown and CSV."""

import csv
import math
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
from pathlib import Path

from hbench.calibration import MIN_KAPPA, MIN_LABELS, Calibration, calibration_status
from hbench.core.models import CostSource, TerminationReason, TrialResult, TrialStatus
from hbench.stats import (
    MAX_RUNS,
    Interval,
    bootstrap_ratio_ci,
    mcnemar_exact,
    mean_over_tasks,
    pareto_front,
    pass_at_k,
    percentile,
    pass_hat_k,
    reps_for_ci_width,
    rerun_disagreement,
    tie_leaders,
    wilson_interval,
)

# The report keeps the names used by `cost_source` in configs and CLI flags.
_SOURCE_BY_NAME: Mapping[str, CostSource | None] = {
    "auto": None,
    "litellm": CostSource.GATEWAY,
    "computed": CostSource.PRICE_TABLE,
    "reported": CostSource.HARNESS,
}
COST_SOURCES = tuple(_SOURCE_BY_NAME)
_NAME_BY_SOURCE: Mapping[CostSource, str] = {s: n for n, s in _SOURCE_BY_NAME.items() if s is not None}


def fmt_money(v: float | None) -> str:
    if v is None:
        return "n/a"
    if math.isinf(v):
        return "inf"
    return f"${v:.4f}" if v < 1 else f"${v:.2f}"


def fmt_int(v: float | None) -> str:
    return "n/a" if v is None or math.isinf(v) else f"{v:,.0f}"


def fmt_tool_calls(v: float | None) -> str:
    """`n/a` when unknown, `inf` when nothing was solved (like cost per solved task)."""
    if v is None:
        return "n/a"
    return "inf" if math.isinf(v) else f"{v:.1f}"


def _task_counts(trials: Sequence[TrialResult]) -> list[tuple[int, int]]:
    """`(runs, passes)` per task."""
    per_task: dict[str, list[bool]] = {}
    for t in trials:
        per_task.setdefault(t.task_id, []).append(t.passed)
    return [(len(outcomes), sum(outcomes)) for outcomes in per_task.values()]


def _cost_interval(
    harness: str, model: str, trials: Sequence[TrialResult], costs: Sequence[float | None]
) -> Interval | None:
    """Bootstrap interval of cost per solved task; none when any cost is unknown or nothing passed."""
    known = [c for c in costs if c is not None]
    if len(known) != len(costs) or not any(t.passed for t in trials):
        return None
    return bootstrap_ratio_ci(known, [t.passed for t in trials], f"{harness}|{model}")


NOISE_STATUSES = frozenset({TrialStatus.PASSED, TrialStatus.FAILED})


def noise_counts(t: TrialResult) -> bool:
    """Only a passed or failed trial says something about noise: `error` and `timeout` are left out (ADR 0015)."""
    return t.status in NOISE_STATUSES


def _rerun_disagreement(trials: Sequence[TrialResult]) -> float | None:
    """The rerun noise of one pair: the disagreement between reps of the same task over its passed/failed trials."""
    by_task: dict[str, list[TrialResult]] = {}
    for t in trials:
        if not noise_counts(t):
            continue
        by_task.setdefault(t.task_id, []).append(t)
    return rerun_disagreement(
        {task: [t.passed for t in sorted(ts, key=lambda t: t.rep)] for task, ts in by_task.items()}
    )


@dataclass(frozen=True, kw_only=True)
class TargetSummary:
    """The figures of one harness x model pair. The field order is the CSV column order.

    A cost that is not fully known is `None`, never 0. A cost or token figure per solved task is
    `inf` when nothing was solved.
    """

    harness: str
    model: str
    cost_source: str
    runs: int
    solved: int
    pass_rate: float
    tokens_total: int
    tokens_per_run: float
    tokens_per_solved: float
    cache_hit: float
    cost_total: float | None
    cost_per_run: float | None
    cost_per_solved: float | None
    cost_per_1m_tokens: float | None
    avg_turns: float
    avg_wall_s: float
    parse_failures: int
    pass_ci_low: float
    pass_ci_high: float
    k: int
    pass_at_k: float
    pass_hat_k: float
    cost_per_solved_ci_low: float | None
    cost_per_solved_ci_high: float | None
    tie_with: int | None
    pareto: bool
    reps_needed: int | None
    null_control: bool
    tool_calls_per_run: float | None
    tool_calls_per_solved: float | None
    errors: int
    wasted_cost: float | None
    rerun_disagreement: float | None
    cost_known: int
    cost_partial: float | None
    latency_p50_s: float
    latency_p95_s: float


def _pair_entry(
    harness: str,
    model: str,
    trials: Sequence[TrialResult],
    source: CostSource | None,
    *,
    errored: Sequence[TrialResult] = (),
    null: bool,
    target_ci_width: float,
) -> TargetSummary:
    n = len(trials)
    solved = sum(1 for t in trials if t.passed)
    tokens = sum(t.usage.total_tokens for t in trials)
    fresh_in = sum(t.usage.input_tokens for t in trials)
    cache_read = sum(t.usage.cache_read_tokens for t in trials)
    picked = [t.usage.costs.pick(source) for t in trials]
    costs = [c for c, _ in picked]
    cost = None if any(c is None for c in costs) else sum(c for c in costs if c is not None)
    known_costs = [c for c in costs if c is not None]
    names = sorted({_NAME_BY_SOURCE[s] for c, s in picked if c is not None})
    calls = [t.usage.tool_calls for t in trials]
    tool_calls = None if any(c is None for c in calls) else sum(c for c in calls if c is not None)
    counts = _task_counts(trials)
    k = min(runs for runs, _ in counts)
    pass_low, pass_high = wilson_interval(solved, n)
    cost_ci = _cost_interval(harness, model, trials, costs)
    wasted = [t.usage.costs.pick(source)[0] for t in errored]
    latencies = [t.latency_s for t in trials]
    return TargetSummary(
        harness=harness,
        model=model,
        cost_source="+".join(names) or "n/a",
        runs=n,
        solved=solved,
        pass_rate=solved / n,
        tokens_total=tokens,
        tokens_per_run=tokens / n,
        tokens_per_solved=tokens / solved if solved else math.inf,
        cache_hit=cache_read / (cache_read + fresh_in) if cache_read + fresh_in else 0,
        cost_total=cost,
        cost_per_run=cost / n if cost is not None else None,
        cost_per_solved=(cost / solved if solved else math.inf) if cost is not None else None,
        cost_per_1m_tokens=cost / tokens * 1e6 if cost is not None and tokens else None,
        avg_turns=sum(t.usage.turns for t in trials) / n,
        avg_wall_s=sum(latencies) / n,
        parse_failures=sum(1 for t in trials if not t.usage.parsed),
        pass_ci_low=pass_low,
        pass_ci_high=pass_high,
        k=k,
        pass_at_k=mean_over_tasks(counts, k, pass_at_k),
        pass_hat_k=mean_over_tasks(counts, k, pass_hat_k),
        cost_per_solved_ci_low=cost_ci[0] if cost_ci else None,
        cost_per_solved_ci_high=cost_ci[1] if cost_ci else None,
        tie_with=None,
        pareto=False,
        reps_needed=reps_for_ci_width(solved / n, target_ci_width, len(counts)),
        null_control=null,
        tool_calls_per_run=tool_calls / n if tool_calls is not None else None,
        tool_calls_per_solved=(tool_calls / solved if solved else math.inf) if tool_calls is not None else None,
        errors=len(errored),
        wasted_cost=None if any(c is None for c in wasted) else sum((c for c in wasted if c is not None), 0.0),
        rerun_disagreement=_rerun_disagreement(trials),
        cost_known=len(known_costs),
        cost_partial=sum(known_costs) if known_costs else None,
        latency_p50_s=percentile(latencies, 0.5),
        latency_p95_s=percentile(latencies, 0.95),
    )


def _with_ties_and_frontier(table: Sequence[TargetSummary]) -> list[TargetSummary]:
    """Fill `tie_with` and `pareto` of a sorted table. Null pairs and unknown costs take part in neither."""
    intervals: list[Interval | None] = [
        None
        if e.null_control or e.cost_per_solved_ci_low is None or e.cost_per_solved_ci_high is None
        else (e.cost_per_solved_ci_low, e.cost_per_solved_ci_high)
        for e in table
    ]
    eligible = [
        (i, e.cost_per_run, e.pass_rate)
        for i, e in enumerate(table)
        if e.cost_per_run is not None and e.solved and not e.null_control
    ]
    flags = pareto_front([(cost, rate) for _, cost, rate in eligible])
    front = {i for (i, _, _), flag in zip(eligible, flags, strict=True) if flag}
    return [
        replace(entry, tie_with=leader, pareto=i in front)
        for i, (entry, leader) in enumerate(zip(table, tie_leaders(intervals), strict=True))
    ]


def aggregate(
    trials: Sequence[TrialResult],
    cost_source: str,
    *,
    null_harnesses: Collection[str] = (),
    target_ci_width: float = 0.2,
) -> list[TargetSummary]:
    """One entry per harness x model pair, cheapest per solved task first (unknown costs next, negative controls last).

    Besides the cost and token figures, each entry carries the uncertainty of its pass rate and cost, ties,
    the Pareto frontier and the repetitions needed for a pass-rate interval of at most `target_ci_width`.
    `error` trials (infrastructure failures) are not scored: they leave every rate and cost figure and are only
    counted in `errors`, with their cost in `wasted_cost` (0.0 when none, unknown when any of them has no cost).
    A pair with no scored trial has no entry (see `unscored_pairs`).
    """
    if cost_source not in _SOURCE_BY_NAME:
        raise ValueError(f"unknown cost source {cost_source!r}: use one of {', '.join(COST_SOURCES)}")
    source = _SOURCE_BY_NAME[cost_source]
    groups: dict[tuple[str, str], list[TrialResult]] = {}
    errored: dict[tuple[str, str], list[TrialResult]] = {}
    for t in trials:
        by_scoring = groups if t.scored else errored
        by_scoring.setdefault((t.target.harness, t.target.model), []).append(t)
    table = [
        _pair_entry(
            h, m, ts, source, errored=errored.get((h, m), ()), null=h in null_harnesses, target_ci_width=target_ci_width
        )
        for (h, m), ts in groups.items()
    ]

    def sort_key(entry: TargetSummary) -> tuple[bool, bool, float, float]:
        c = entry.cost_per_solved
        return (entry.null_control, c is None, c if c is not None else 0, -entry.pass_rate)

    table.sort(key=sort_key)
    return _with_ties_and_frontier(table)


def unscored_pairs(trials: Sequence[TrialResult]) -> list[tuple[str, str, int]]:
    """`(harness, model, error_count)` of the pairs whose every trial is an `error`: they have no table entry."""
    scored = {(t.target.harness, t.target.model) for t in trials if t.scored}
    errors = Counter((t.target.harness, t.target.model) for t in trials if not t.scored)
    return sorted((h, m, n) for (h, m), n in errors.items() if (h, m) not in scored)


def write_csv(table: Sequence[TargetSummary], path: Path) -> None:
    if not table:  # every trial was an error: nothing to rank
        path.write_text("")
        return
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=[field.name for field in fields(TargetSummary)])
        w.writeheader()
        w.writerows(asdict(entry) for entry in table)


_HEAD = (
    "| # | Harness | Model | Solved | Pass rate | Cost/solved | Cost/run "
    "| Cost/1M tokens | Tokens/solved | Tokens/run | Cache hit | Turns | Time (s) | p50 (s) | p95 (s) "
    "| Cost source | Pass 95% CI | pass@k | pass^k | Cost/solved 95% CI | Tie | Pareto "
    "| Tool calls/run | Tool calls/solved | Errors | Wasted cost | Noise |"
)
_COLUMNS = 27


def _range(low: float | None, high: float | None, fmt: Callable[[float], str], unit: str = "") -> str:
    return "n/a" if low is None or high is None else f"{fmt(low)}–{fmt(high)}{unit}"


def _cost_source_cell(t: TargetSummary) -> str:
    """The cost source; a partly known cost adds its coverage and the sum of the known costs (not ranked)."""
    if t.cost_partial is None or t.cost_known == t.runs:
        return str(t.cost_source)
    return f"{t.cost_source} ({t.cost_known}/{t.runs} costs, partial {fmt_money(t.cost_partial)})"


def _table_line(i: int, t: TargetSummary) -> str:
    return (
        f"| {i} | {t.harness} | {t.model} | {t.solved}/{t.runs} "
        f"| {t.pass_rate:.0%} | {fmt_money(t.cost_per_solved)} | {fmt_money(t.cost_per_run)} "
        f"| {fmt_money(t.cost_per_1m_tokens)} | {fmt_int(t.tokens_per_solved)} "
        f"| {fmt_int(t.tokens_per_run)} | {t.cache_hit:.0%} | {t.avg_turns:.1f} "
        f"| {t.avg_wall_s:.0f} | {t.latency_p50_s:.0f} | {t.latency_p95_s:.0f} | {_cost_source_cell(t)} "
        f"| {_range(t.pass_ci_low, t.pass_ci_high, lambda v: f'{v * 100:.0f}', '%')} "
        f"| {t.pass_at_k:.0%} (k={t.k}) | {t.pass_hat_k:.0%} (k={t.k}) "
        f"| {_range(t.cost_per_solved_ci_low, t.cost_per_solved_ci_high, fmt_money)} "
        f"| {'' if t.tie_with is None else f'={t.tie_with}'} | {'yes' if t.pareto else ''} "
        f"| {fmt_tool_calls(t.tool_calls_per_run)} | {fmt_tool_calls(t.tool_calls_per_solved)} "
        f"| {t.errors} | {fmt_money(t.wasted_cost)} "
        f"| {'-' if t.rerun_disagreement is None else f'{t.rerun_disagreement:.0%}'} |"
    )


def _name(t: TargetSummary) -> str:
    return f"{t.harness}/{t.model}"


def _recommendation_lines(table: Sequence[TargetSummary], within_pp: float) -> list[str]:
    """The cheapest pair per solved task among those within `within_pp` points of the best pass rate."""
    real = [t for t in table if not t.null_control]
    if not real:
        return []
    best = max(t.pass_rate for t in real)
    eligible = [
        t for t in real if t.solved and t.cost_per_solved is not None and t.pass_rate >= best - within_pp / 100 - 1e-9
    ]
    if not eligible:
        return []
    pick = min(eligible, key=lambda t: t.cost_per_solved or 0.0)
    return [
        "",
        f"**Recommendation:** {_name(pick)} — cheapest per solved task within {within_pp:g} pp "
        f"of the best pass rate ({best:.0%}).",
    ]


def _pareto_lines(table: Sequence[TargetSummary]) -> list[str]:
    front = [t for t in table if t.pareto]
    if not front:
        return []
    lines = ["", "## Pareto frontier (cost per run × pass rate)", ""]
    return lines + [f"- {_name(t)}: {fmt_money(t.cost_per_run)} per run, {t.pass_rate:.0%}" for t in front]


def _null_control_lines(table: Sequence[TargetSummary]) -> list[str]:
    nulls = [t for t in table if t.null_control]
    if not nulls:
        return []
    passed = [t for t in nulls if t.solved]
    lines = ["", "## Negative control", ""]
    if not passed:
        return lines + ["null control solved nothing."]
    names = ", ".join(f"{_name(t)} ({t.solved}/{t.runs})" for t in passed)
    return lines + [f"**Warning:** null control solved tasks: {names}. The hidden tests are too lenient."]


def _real_trials(trials: Sequence[TrialResult], null_harnesses: Collection[str]) -> list[TrialResult]:
    """Trials of the harnesses that are not a negative control."""
    return [t for t in trials if t.target.harness not in null_harnesses]


def task_discrimination(trials: Sequence[TrialResult]) -> tuple[list[str], list[str]]:
    """Task ids solved in every run (saturated) and in none (unsolved), over the scored `trials`."""
    outcomes: dict[str, list[bool]] = {}
    for t in trials:
        if not t.scored:
            continue
        outcomes.setdefault(t.task_id, []).append(t.passed)
    saturated = sorted(task for task, o in outcomes.items() if all(o))
    unsolved = sorted(task for task, o in outcomes.items() if not any(o))
    return saturated, unsolved


def drop_saturated(trials: Sequence[TrialResult], null_harnesses: Collection[str] = ()) -> list[TrialResult]:
    """`trials` without the tasks every non-null run solved: they cannot tell the pairs apart."""
    saturated, _ = task_discrimination(_real_trials(trials, null_harnesses))
    return [t for t in trials if t.task_id not in saturated]


def _discrimination_lines(table: Sequence[TargetSummary], trials: Sequence[TrialResult]) -> list[str]:
    null = {t.harness for t in table if t.null_control}
    saturated, unsolved = task_discrimination(_real_trials(trials, null))
    lines = []
    if saturated:
        lines.append(f"- Saturated (solved in every run): {', '.join(saturated)}")
    if unsolved:
        lines.append(f"- Unsolved (never solved): {', '.join(unsolved)}")
    return ["", "## Discrimination", ""] + lines if lines else []


def _outcomes(trials: Sequence[TrialResult], pair: tuple[str, str]) -> dict[tuple[str, int], bool]:
    return {(t.task_id, t.rep): t.passed for t in trials if t.scored and (t.target.harness, t.target.model) == pair}


def _paired_lines(table: Sequence[TargetSummary], trials: Sequence[TrialResult]) -> list[str]:
    """Exact McNemar test between the best-ranked real pair and every other real pair, pairing runs by task and rep."""
    real = [(rank, t) for rank, t in enumerate(table, 1) if not t.null_control]
    if len(real) < 2:
        return []
    (ref_rank, ref), others = real[0], real[1:]
    ref_out = _outcomes(trials, (ref.harness, ref.model))
    lines = []
    for rank, t in others:
        out = _outcomes(trials, (t.harness, t.model))
        shared = ref_out.keys() & out.keys()
        if not shared:
            continue
        b = sum(ref_out[k] and not out[k] for k in shared)
        c = sum(out[k] and not ref_out[k] for k in shared)
        lines.append(f"- #{rank} {_name(t)}: b={b}, c={c}, p={mcnemar_exact(b, c):.4f}")
    if not lines:
        return []
    note = f"b: only #{ref_rank} solved the run; c: only the other pair did."
    return ["", f"## Paired comparison vs #{ref_rank} (McNemar, exact)", "", note, ""] + lines


def _reps_text(t: TargetSummary, trials: Sequence[TrialResult]) -> str:
    if t.reps_needed is not None:
        return str(t.reps_needed)
    own = [x for x in trials if (x.target.harness, x.target.model) == (t.harness, t.model)]
    return f"more than {MAX_RUNS // len(_task_counts(own))}"


def _repetitions_lines(
    table: Sequence[TargetSummary], trials: Sequence[TrialResult], target_ci_width: float
) -> list[str]:
    real = [t for t in table if not t.null_control]
    if not real:
        return []
    lines = [
        f"- To reach a pass-rate CI width of {target_ci_width:.2f}: "
        f"{_name(t)} needs {_reps_text(t, trials)} reps per task."
        for t in real
    ]
    return ["", "## Repetitions", ""] + lines


def _per_task_lines(table: Sequence[TargetSummary], trials: Sequence[TrialResult]) -> list[str]:
    pairs = [(t.harness, t.model) for t in table]
    lines = [
        "",
        "## Per task (solved/runs)",
        "",
        "| Task | " + " | ".join(f"{h}<br>{m}" for h, m in pairs) + " |",
        "|---|" + "---|" * len(pairs),
    ]
    for task in sorted({t.task_id for t in trials}):
        cells = []
        for h, m in pairs:
            rs = [t for t in trials if t.task_id == task and t.target.harness == h and t.target.model == m]
            cells.append(f"{sum(t.passed for t in rs)}/{len(rs)}" if rs else "-")
        lines.append(f"| {task} | " + " | ".join(cells) + " |")
    return lines


def _suite_kind_of(task_id: str, suite_kinds: Mapping[str, str]) -> str | None:
    """The kind of the suite a task id (`<suite>/<task>`) belongs to; none for a config task or an unknown suite."""
    suite, slash, _ = task_id.partition("/")
    return suite_kinds.get(suite) if slash else None


def _failed_regressions(table: Sequence[TargetSummary], regression: Sequence[TrialResult]) -> list[str]:
    """`pair (task solved/runs)` for every regression task a real (non-null) pair did not solve in every run."""
    failed = []
    for entry in table:
        if entry.null_control:
            continue
        mine = [t for t in regression if (t.target.harness, t.target.model) == (entry.harness, entry.model)]
        for task in sorted({t.task_id for t in mine}):
            runs = [t for t in mine if t.task_id == task]
            if not all(t.passed for t in runs):
                failed.append(f"{_name(entry)} ({task} {sum(t.passed for t in runs)}/{len(runs)})")
    return failed


def _suite_kind_lines(
    table: Sequence[TargetSummary], trials: Sequence[TrialResult], suite_kinds: Mapping[str, str]
) -> list[str]:
    """Solved/runs per pair for each suite kind, and a warning for every regression task a real pair failed.
    Only when the trials come from more than one kind: a lone kind says nothing the main table does not."""
    by_kind: dict[str, list[TrialResult]] = {}
    for t in trials:
        kind = _suite_kind_of(t.task_id, suite_kinds)
        if kind is not None:
            by_kind.setdefault(kind, []).append(t)
    if len(by_kind) < 2:
        return []
    pairs = [(t.harness, t.model) for t in table]
    lines = [
        "",
        "## By suite kind",
        "",
        "| Kind | " + " | ".join(f"{h}<br>{m}" for h, m in pairs) + " |",
        "|---|" + "---|" * len(pairs),
    ]
    for kind in sorted(by_kind):
        cells = []
        for h, m in pairs:
            rs = [t for t in by_kind[kind] if t.target.harness == h and t.target.model == m]
            cells.append(f"{sum(t.passed for t in rs)}/{len(rs)}" if rs else "-")
        lines.append(f"| {kind} | " + " | ".join(cells) + " |")
    failed = _failed_regressions(table, by_kind.get("regression", []))
    if failed:
        lines += ["", f"**Warning:** regression tasks failed: {', '.join(failed)}"]
    return lines


_JUDGE_PREFIX = "llm_rubric:"


def _judge_lines(judged: Sequence[TrialResult], calibration: Calibration | None) -> list[str]:
    """`## Judges`: every rubric version x judge model pair that scored an artifact, calibrated or **experimental**.
    A pair is calibrated when `calibration` is for that rubric id, version and model, with kappa >= `MIN_KAPPA` on at
    least `MIN_LABELS` labels. Only results that name both the rubric and the judge count."""
    pairs = sorted(
        {
            (g.grader.removeprefix(_JUDGE_PREFIX), g.grader_version, g.judge)
            for t in judged
            for g in t.graders
            if g.grader.startswith(_JUDGE_PREFIX) and g.judge is not None
        }
    )
    if not pairs:
        return []
    lines = [
        "",
        "## Judges",
        "",
        f"A judge is calibrated when its calibration file matches the rubric version and judge model, with kappa >= "
        f"{MIN_KAPPA} on at least {MIN_LABELS} human labels. Scores of an **experimental** judge are not validated.",
        "",
        "| Rubric | Version | Judge | Status |",
        "|---|---|---|---|",
    ]
    for rubric, version, judge in pairs:
        reason = calibration_status(calibration, rubric, version, judge)
        status = (
            f"calibrated (kappa {calibration.kappa:.2f}, {calibration.n} labels)"
            if reason is None and calibration
            else f"**experimental** ({reason})"
        )
        lines.append(f"| {rubric} | {version} | {judge} | {status} |")
    return lines


def _no_scored_lines(trials: Sequence[TrialResult]) -> list[str]:
    pairs = unscored_pairs(trials)
    if not pairs:
        return []
    return ["", "## No scored trials", ""] + [f"- {h}/{m}: {n} error trial(s)" for h, m, n in pairs]


def _failure_reason_lines(trials: Sequence[TrialResult]) -> list[str]:
    """`## Failure reasons`: trials per target and `termination_reason`, errors and failures alike (ADR 0014).
    Empty when no trial has a reason other than `none`."""
    counts = Counter(
        (t.target.harness, t.target.model, t.termination_reason.value)
        for t in trials
        if t.termination_reason not in (None, TerminationReason.NONE)
    )
    if not counts:
        return []
    return [
        "",
        "## Failure reasons",
        "",
        "| Harness | Model | Reason | Trials |",
        "|---|---|---|---|",
        *(f"| {h} | {m} | {reason} | {n} |" for (h, m, reason), n in sorted(counts.items())),
    ]


def render_markdown(
    table: Sequence[TargetSummary],
    trials: Sequence[TrialResult],
    cost_source: str,
    now: datetime,
    *,
    recommend_within_pp: float = 5.0,
    target_ci_width: float = 0.2,
    suite_kinds: Mapping[str, str] | None = None,
    judged: Sequence[TrialResult] = (),
    calibration: Calibration | None = None,
    only: Sequence[str] = (),
) -> str:
    """The summary. `only` names the harnesses the report was limited to and adds a `Filtered:` line.
    `suite_kinds` maps a suite name to its kind and adds the `## By suite kind` section. `judged`
    are the contract trials with grader results (`trials.jsonl`): when one has an `llm_rubric` result, the
    `## Judges` section lists each rubric x judge pair, checked against `calibration`."""
    lines = [
        f"# Harness x model — {now.strftime('%Y-%m-%d %H:%M')}",
        "",
        *([f"Filtered: harnesses {', '.join(sorted(only))}.", ""] if only else []),
        f"Cost source: `{cost_source}` (auto = litellm > computed > reported). Sorted by cost per solved task.",
        "",
        _HEAD,
        "|" + "---|" * _COLUMNS,
    ]
    lines += [_table_line(i, t) for i, t in enumerate(table, 1)]
    unscored = _no_scored_lines(trials)
    reasons = _failure_reason_lines(trials)
    trials = [t for t in trials if t.scored]
    bad = [t for t in table if t.parse_failures]
    if bad:
        lines += [
            "",
            "**Warning:** no token data from the harness for: "
            + ", ".join(f"{t.harness}/{t.model} ({t.parse_failures})" for t in bad)
            + ". See `results/logs/*.agent.jsonl`.",
        ]
    lines += _recommendation_lines(table, recommend_within_pp)
    lines += _pareto_lines(table)
    lines += _null_control_lines(table)
    lines += _discrimination_lines(table, trials)
    lines += _paired_lines(table, trials)
    lines += _repetitions_lines(table, trials, target_ci_width)
    lines += _per_task_lines(table, trials)
    lines += _suite_kind_lines(table, trials, suite_kinds or {})
    lines += reasons
    lines += _judge_lines(judged, calibration)
    lines += unscored
    return "\n".join(lines) + "\n"
