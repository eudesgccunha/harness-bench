#!/usr/bin/env python3
"""harness-bench: compare coding-agent harness x model pairs.

Metrics per pair: pass rate, tokens, cost per run, cost per solved task,
cost per 1M tokens. Python 3.12+, standard library only.

Usage:
  python3 harness_bench.py run    --config config.json [--reps 3] [--only HARNESS] [--keep] [--dry-run]
  python3 harness_bench.py reconcile --config config.json   # pull real spend from LiteLLM
  python3 harness_bench.py report --config config.json
"""

import argparse
import contextlib
import hashlib
import json
import os
import platform
import secrets
import shlex
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if sys.version_info < (3, 12):
    sys.exit("Python 3.12+ required")

from hbench import attempt, cli, config, execution, report, textsafe, workspace  # noqa: E402
from hbench import runners as _runners  # noqa: E402
from hbench.calibration import Calibration, read_calibration  # noqa: E402
from hbench.core.convert import row_from_trial, trial_from_row_lenient, trials_from_rows  # noqa: E402
from hbench.core.ids import new_run_id, trial_id  # noqa: E402
from hbench.core.models import INFRA_REASONS, GraderResult, RunInfo, Target, TerminationReason, TrialResult  # noqa: E402
from hbench.termination import classify_agent  # noqa: E402
from hbench.graders import GRADERS as GRADERS, GradePlan, grade_plan  # noqa: E402
from hbench.results import HEARTBEAT_FILE, Heartbeat, ResumeError, RunWriter, apply_gateway_costs  # noqa: E402
from hbench.results import locked_append, rewrite_locked  # noqa: E402
from hbench.results import heartbeat_is_live, read_heartbeat, read_trials  # noqa: E402
from hbench.runners import PARSERS as PARSERS, empty_usage as empty_usage, json_lines as json_lines  # noqa: E402
from hbench.runners import num as num, runner_for  # noqa: E402
from hbench.judge import GatewayJudge, Judge, JudgeError  # noqa: E402
from hbench.net import NoRedirect, check_litellm_url  # noqa: E402
from hbench.config import JUDGE_MAX_ARTIFACT_BYTES, JUDGE_TIMEOUT, check_cost_source, check_judge_section  # noqa: E402
from hbench.config import config_hash, expand_suites, load_config_suites, report_options  # noqa: E402
from hbench.config import suite_version_of, uses_judge, validate_and_warn  # noqa: E402
from hbench.env import base_env, expand_env, require_env_ref, spend_key_vars  # noqa: E402
from hbench.errors import ConfigError, exit_on_config_error  # noqa: E402
from hbench.plugins import PluginError, redactor_for  # noqa: E402
from hbench.runners.base import HarnessRunner, ParseUsage, build_argv  # noqa: E402
from hbench.sinks.base import Sink  # noqa: E402
from hbench.sinks.feed import SinkFeed  # noqa: E402
from hbench.sandboxes import Sandbox, SandboxError  # noqa: E402
from hbench.suites import SuiteError  # noqa: E402

VERSION = "0.0.0"

# The parsers live in `hbench.runners`. They are re-exported under the legacy names.
parse_claude: ParseUsage = _runners.parse_claude
parse_opencode: ParseUsage = _runners.parse_opencode
parse_pi: ParseUsage = _runners.parse_pi
parse_cursor: ParseUsage = _runners.parse_cursor
parse_codex: ParseUsage = _runners.parse_codex
parse_null: ParseUsage = _runners.parse_null


# ---------------------------------------------------------------- helpers


# ---------------------------------------------------------------- cost


def computed_cost(u: Mapping[str, Any], price: Mapping[str, Any] | None) -> float | None:
    """Cost from token counts and a USD per 1M tokens price entry."""
    if not price or not any(v for k, v in price.items() if not k.startswith("_")):
        return None  # missing or all-zero price entry: fall back to reported cost
    out_price = price.get("output", 0)
    cost: float = (
        u["input"] * price.get("input", 0)
        + (u["output"] + u["reasoning"]) * out_price
        + u["cache_read"] * price.get("cache_read", price.get("input", 0))
        + u["cache_write"] * price.get("cache_write", price.get("input", 0))
    ) / 1e6
    return cost


# ---------------------------------------------------------------- safety helpers

MAX_JUDGE_REPLY_BYTES = 1_000_000


def make_sandbox(cfg: Mapping[str, Any]) -> Sandbox:
    """The sandbox of the config (ADR 0010); exits with a message when its section is invalid."""
    with exit_on_config_error():
        return config.make_sandbox(cfg)


def make_sinks(cfg: Mapping[str, Any], base: Path) -> list[Sink]:
    """The sinks of the config (ADR 0011); exits with a message when a `sinks` entry is invalid."""
    with exit_on_config_error():
        return config.make_sinks(cfg, base)


def is_sandboxed(cfg: Mapping[str, Any]) -> bool:
    return make_sandbox(cfg).isolated


def require_sandbox(cfg: Mapping[str, Any], allow_unsandboxed: bool) -> None:
    """Exit unless commands run in the configured sandbox or the user accepted the risk. Every command that
    executes agent or task code (`run`, `suite validate --run`) starts with this check."""
    if not is_sandboxed(cfg) and not allow_unsandboxed:
        sys.exit(
            "No sandbox configured. Agents run without approval prompts and the test\n"
            "command executes agent-written code as your user. Set sandbox (type docker, or a\n"
            "prefix) in the config (see HARNESS_BENCH.md) or pass --allow-unsandboxed inside a disposable VM."
        )


# ---------------------------------------------------------------- run


def build_cmd(template: list[str], model: str, prompt: str) -> list[str]:
    return build_argv(template, model, prompt)


def done_keys(results_path: Path, *, with_errors: bool = False) -> set[tuple[Any, ...]]:
    """The (task, harness, model, rep) of the rows in `results.jsonl`. A row of an infrastructure error is not done:
    a resume runs it again (`with_errors` keeps it)."""
    keys = set()
    if results_path.exists():
        infra = {reason.value for reason in INFRA_REASONS}
        latest: dict[tuple[Any, ...], bool] = {}
        for obj in json_lines(results_path.read_text()):
            latest[(obj["task"], obj["harness"], obj["model"], obj["rep"])] = obj.get("termination_reason") in infra
        keys = {key for key, is_error in latest.items() if with_errors or not is_error}
    return keys


def resolve_work_root(cfg: Mapping[str, Any], base: Path) -> Path:
    """Work directories live outside the benchmark repo, so the agent's cwd does not
    sit next to hidden tests, config and results."""
    if cfg.get("work_dir"):
        root = (base / Path(expand_env(cfg["work_dir"])).expanduser()).resolve()  # relative: to the config dir
        if root.is_relative_to(base.resolve()):
            sys.exit(f"work_dir {root} is inside the benchmark repo; use a path outside it")
        root.mkdir(parents=True, exist_ok=True)
        return root
    root = Path(tempfile.mkdtemp(prefix="harness-bench-work-"))
    plant_token(root)
    return root


OWNER_MARK_FILE = ".hb-owner"


def plant_token(directory: Path) -> str:
    """Put a random token in a private temp dir the engine made, and return it. A killed run's heartbeat names the
    token, and resume deletes only a dir that still holds it: a heartbeat file cannot make it delete another dir."""
    token = secrets.token_hex(16)
    fd = os.open(directory / OWNER_MARK_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return token


def holds_token(directory: Path, token: object) -> bool:
    """Whether `directory` holds exactly the (non-empty) `token`."""
    try:
        return isinstance(token, str) and bool(token) and (directory / OWNER_MARK_FILE).read_text() == token
    except OSError:
        return False


@dataclass(frozen=True)
class TaskCheck:
    """Behavioral check of a suite task: the graders must fail on the untouched repo and pass with the solution."""

    task_id: str
    untouched_passed: bool
    solution_passed: bool
    lost: bool = False
    """A container could not be shown to be gone, so the passes prove nothing."""

    @property
    def ok(self) -> bool:
        return not self.lost and not self.untouched_passed and self.solution_passed

    @property
    def status(self) -> str:
        if self.lost:
            return "container lost"
        problems = [
            *(["trivially passing"] if self.untouched_passed else []),
            *([] if self.solution_passed else ["solution fails"]),
        ]
        return ", ".join(problems) or "ok"


def run_task_attempt(
    cfg: Mapping[str, Any],
    task: Mapping[str, Any],
    base: Path,
    work_root: Path,
    git_root: Path,
    tag: str,
    solution: Path | None,
    lost: list[str],
) -> bool:
    """One attempt at `task` the way `run` makes it, with the files of `solution` copied over the repo in place of an
    agent. Whether the graders passed. A container that cannot be shown to be gone is recorded in `lost` and the
    attempt fails; a sandbox that cannot be created is raised."""
    logs_dir = work_root / "logs"
    logs_dir.mkdir(exist_ok=True)
    secrets = [os.environ.get(v, "") for v in spend_key_vars(cfg)]
    with_task = {**cfg, "tasks": [task]}
    request = attempt.AttemptRequest(
        task=task,
        base=base,
        tag=tag,
        session_name=textsafe.safe(tag),
        sandbox=make_sandbox(cfg),
        work_root=work_root,
        git_root=git_root,
        logs_dir=logs_dir,
        env=base_env(cfg),
        secrets=secrets,
        grade_plan=grade_plan(task),
        make_judge=lambda: make_judge(
            with_task, secrets, load_redactor(cfg["judge"]) if uses_judge(with_task) else None
        ),
        snapshot_dir=lambda: Path(tempfile.mkdtemp(prefix=f".{tag}.protected-", dir=work_root)),
        destroy=lambda session: execution.destroy_or_warn(session, tag),
        lost=lost,
        beat=lambda phase: None,
    )
    passed = attempt.run_attempt(request, attempt.CopySolution(solution)).passed
    workspace.rmtree_inside(request.workdir, work_root)
    return passed


def validate_task_behavior(cfg: Mapping[str, Any], task: Mapping[str, Any], base: Path, work_root: Path) -> TaskCheck:
    """The M2 check of a suite task (needs its `solution` key): the graders on the untouched repo and with the
    solution. It runs repo and test code only through the engine path of `run`: `prepare_workdir`, `run_step` (so
    `wrap()`, the env allowlist and log redaction) and `rmtree_inside`. The caller has applied `require_sandbox`."""
    slug = textsafe.safe(task["id"])
    lost: list[str] = []
    with tempfile.TemporaryDirectory(prefix="harness-bench-git-") as git_root:
        untouched = run_task_attempt(
            cfg, task, base, work_root, Path(git_root), f"validate-{slug}-untouched", None, lost
        )
        solved = run_task_attempt(
            cfg, task, base, work_root, Path(git_root), f"validate-{slug}-solution", Path(task["solution"]), lost
        )
    return TaskCheck(task_id=task["id"], untouched_passed=untouched, solution_passed=solved, lost=bool(lost))


def make_run_info(
    cfg: Mapping[str, Any], only: Sequence[str] | None, sandbox: Sandbox, reps: int | None = None
) -> RunInfo:
    """Metadata of this `run`. The config hash covers `${VAR}` references, never expanded values, and the
    config as written: the tasks that came from suites are not part of it."""
    targets = tuple(
        Target(
            harness=pair["harness"],
            harness_version=runner_for(cfg["harnesses"][pair["harness"]]).version(),
            model=pair["model"],
            params={},
        )
        for pair in cfg["matrix"]
        if not only or pair["harness"] in only
    )
    return RunInfo(
        run_id=new_run_id(),
        started_at=datetime.now(UTC),
        finished_at=None,
        harness_bench_version=VERSION,
        config_sha256=config_hash(cfg),
        suite_version=suite_version_of(cfg["tasks"]),
        python=platform.python_version(),
        platform=platform.platform(),
        sandboxed=sandbox.isolated,
        sandbox=sandbox.describe(),
        reps=reps,
        targets=targets,
    )


def cmd_run(args: argparse.Namespace, cfg: Mapping[str, Any], base: Path) -> None:
    """Run the matrix. The baseline git dirs of the trials live in a private temp dir that is always removed: not in
    `work_dir`, whose names an unsandboxed agent could guess."""
    with tempfile.TemporaryDirectory(prefix="harness-bench-git-") as git_root:
        plant_token(Path(git_root))
        _run_matrix(args, cfg, base, Path(git_root))


@dataclass(frozen=True)
class _Matrix:
    """What every trial of one `run` shares."""

    cfg: Mapping[str, Any]
    base: Path
    work_root: Path
    git_root: Path
    logs_dir: Path
    results_path: Path
    writer: RunWriter
    heartbeat: Heartbeat
    sandbox: Sandbox
    plans: Mapping[str, GradePlan]
    redactor: Callable[[str], str] | None
    secrets: Sequence[str]
    keep: bool
    resuming: bool
    sinks: SinkFeed


@dataclass(frozen=True)
class _Planned:
    """One trial of the matrix, before it runs."""

    task: Mapping[str, Any]
    harness: Mapping[str, Any]
    hname: str
    model: str
    rep: int
    runner: HarnessRunner
    price: Mapping[str, Any] | None


def planned_trials(cfg: Mapping[str, Any], only: Sequence[str] | None, reps: int) -> Iterator[_Planned]:
    """Every trial of the matrix in run order: pairs, then tasks, then repetitions."""
    for pair in cfg["matrix"]:
        if only and pair["harness"] not in only:
            continue
        for task in cfg["tasks"]:
            for rep in range(1, reps + 1):
                yield planned_trial(cfg, pair, task, rep)


def planned_trial(cfg: Mapping[str, Any], pair: Mapping[str, Any], task: Mapping[str, Any], rep: int) -> _Planned:
    """The trial of one matrix pair, one task and one repetition."""
    hname, model = pair["harness"], pair["model"]
    harness = cfg["harnesses"][hname]
    price = cfg.get("prices", {}).get(pair.get("price", model))
    return _Planned(task, harness, hname, model, rep, runner_for(harness), price)


def planned_trial_id(run_id: str, planned: _Planned) -> str:
    """The `trial_id` the trial will have in `trials.jsonl`: known before it runs, so resume can match it."""
    target = Target(harness=planned.hname, harness_version=planned.runner.version(), model=planned.model, params={})
    return trial_id(run_id, planned.task["id"], target.target_id, planned.rep)


def open_resumed_run(out_dir: Path, run_id: str, cfg: Mapping[str, Any], force: bool) -> RunWriter:
    """The writer of the run `run_id` for `--resume`. Exits with a message when the run cannot be resumed: it does not
    exist, its files are invalid, the config is not the one it ran with, or a live process still holds it."""
    try:
        writer = RunWriter.open_existing(out_dir, run_id)
        writer.trials()  # reads trials.jsonl now, so a bad file stops the resume before anything runs
    except ResumeError as e:
        sys.exit(f"resume: {e}")
    if writer.info.config_sha256 != config_hash(cfg):
        sys.exit(f"resume: the config changed since run {run_id} started; resume it with the config it ran with")
    if not force and heartbeat_is_live(writer.run_dir / HEARTBEAT_FILE):
        sys.exit(f"resume: run {run_id} is still running (its heartbeat is fresh and its process alive); use --force")
    return writer


def discard_leftovers(heartbeat_path: Path) -> None:
    """Remove the private temp dirs a killed run left (its baseline git dirs and its work dir, with the env files in
    it). The paths come from its heartbeat file, which an agent may have written, so a dir is removed only when it
    sits directly in the temp dir, is no link, has the engine's name and holds the token the heartbeat names."""
    data = read_heartbeat(heartbeat_path) or {}
    tmp = Path(tempfile.gettempdir())
    for key, prefix in (("git", "harness-bench-git-"), ("work", "harness-bench-work-")):
        value = data.get(f"{key}_root")
        path = Path(value) if isinstance(value, str) else None
        owned = path and path.name.startswith(prefix) and path.parent.resolve() == tmp.resolve()
        if owned and path and not path.is_symlink() and holds_token(path, data.get(f"{key}_token")):
            workspace.rmtree_inside(path, tmp)


def restore_legacy_rows(writer: RunWriter, results_path: Path) -> None:
    """Write the `results.jsonl` row of every trial of the run that has none: a run killed between the two files."""
    done = done_keys(results_path)
    recorded = done_keys(results_path, with_errors=True)
    for trial in writer.trials():
        key = (trial.task_id, trial.target.harness, trial.target.model, trial.rep)
        # an `error` trial whose row is an error row is in place; a scored trial needs a row that is not one
        if key not in (done if trial.scored else recorded):
            locked_append(results_path, json.dumps(row_from_trial(trial)) + "\n")


def _run_matrix(args: argparse.Namespace, cfg: Mapping[str, Any], base: Path, git_root: Path) -> None:
    with exit_on_config_error():
        cfg = expand_suites(cfg, base)
        validate_and_warn(cfg)
    resume_id = getattr(args, "resume", None)
    if resume_id and args.dry_run:
        sys.exit("resume: --resume and --dry-run cannot be combined")
    sandbox = make_sandbox(cfg)
    if not args.dry_run:
        require_sandbox(cfg, args.allow_unsandboxed)
    out_dir = base / cfg.get("output_dir", "results")
    out_dir.mkdir(parents=True, exist_ok=True)
    logs_dir = out_dir / "logs"
    logs_dir.mkdir(exist_ok=True)
    results_path = out_dir / "results.jsonl"
    reps = args.reps or cfg.get("reps", 1)
    writer = None
    if resume_id:
        writer = open_resumed_run(out_dir, resume_id, cfg, getattr(args, "force", False))
        discard_leftovers(writer.run_dir / HEARTBEAT_FILE)
        restore_legacy_rows(writer, results_path)
    work_root = None if args.dry_run else resolve_work_root(cfg, base)
    if work_root:
        print(f"work dir: {work_root}")
    if not (args.dry_run or resume_id):
        writer = RunWriter(out_dir, make_run_info(cfg, args.only, sandbox, reps))
    finished = done_keys(results_path)
    finished_ids = writer.finished_trial_ids() if writer else set()
    shared = None
    secrets = [os.environ.get(v, "") for v in spend_key_vars(cfg)]
    if work_root and writer:  # a dry run has neither
        # The temp dirs a killed run leaves are found again by resume through these paths and tokens.
        paths = {"git_root": str(git_root), "git_token": (git_root / OWNER_MARK_FILE).read_text()}
        if not cfg.get("work_dir"):
            paths |= {"work_root": str(work_root), "work_token": (work_root / OWNER_MARK_FILE).read_text()}
        shared = _Matrix(
            cfg=cfg,
            base=base,
            work_root=work_root,
            git_root=git_root,
            logs_dir=logs_dir,
            results_path=results_path,
            writer=writer,
            heartbeat=Heartbeat(writer.run_dir / HEARTBEAT_FILE, extra=paths),
            sandbox=sandbox,
            plans={task["id"]: grade_plan(task) for task in cfg["tasks"]},
            redactor=load_redactor(cfg["judge"]) if uses_judge(cfg) else None,
            secrets=secrets,
            keep=args.keep,
            resuming=bool(resume_id),
            sinks=SinkFeed(
                make_sinks(cfg, base),
                lambda message: print(textsafe.redact(message, secrets), file=sys.stderr),
            ),
        )
        shared.sinks.open(writer.info)

    try:
        try:
            with shared.heartbeat if shared else contextlib.nullcontext():
                for planned in planned_trials(cfg, args.only, reps):
                    task, hname, model, rep = planned.task, planned.hname, planned.model, planned.rep
                    key = (task["id"], hname, model, rep)
                    tid = planned_trial_id(writer.info.run_id, planned) if writer else ""
                    if (key in finished or tid in finished_ids) and not args.dry_run:
                        print(f"skip  {key} (done)")
                        continue
                    if shared is None:  # dry run: no work dir and no writer
                        print(shlex.join(planned.runner.command(model, task["prompt"])))
                        continue
                    _run_trial(shared, planned, tid)
        finally:  # also when a trial raises: the private work dir is never left behind
            if work_root and not args.keep and not cfg.get("work_dir"):
                shutil.rmtree(work_root, ignore_errors=True)
        if writer:
            writer.close(datetime.now(UTC))
    finally:  # the sinks see the run as `writer.close` left it (unfinished after an error or Ctrl-C) and are released
        if shared:
            shared.sinks.close(shared.writer.info)
    if not args.dry_run and not getattr(args, "no_report", False):
        cmd_report(args, cfg, base)


def sink_feed(cfg: Mapping[str, Any], base: Path) -> SinkFeed:
    """The sinks of the config behind a feed that reports a failing sink (with secrets redacted) and never raises."""
    secrets = [os.environ.get(v, "") for v in spend_key_vars(cfg)]
    return SinkFeed(make_sinks(cfg, base), lambda message: print(textsafe.redact(message, secrets), file=sys.stderr))


def run_trial_isolated(
    cfg: Mapping[str, Any], base: Path, writer: RunWriter, planned: _Planned, tid: str
) -> TrialResult:
    """One trial of a run that other workers share (ADR 0012): its own private work dir (unless `work_dir` is set),
    its own private baseline git dir, its own sandbox session and its own sink feed, all gone when it returns or
    raises. It is `_run_trial`, so every defense of `run` applies. The caller has validated the trial and checked the
    sandbox rule."""
    logs_dir = base / cfg.get("output_dir", "results") / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    secrets = [os.environ.get(v, "") for v in spend_key_vars(cfg)]
    with tempfile.TemporaryDirectory(prefix="harness-bench-git-") as git_root:
        plant_token(Path(git_root))
        work_root = resolve_work_root(cfg, base)
        try:
            shared = _Matrix(
                cfg=cfg,
                base=base,
                work_root=work_root,
                git_root=Path(git_root),
                logs_dir=logs_dir,
                results_path=logs_dir.parent / "results.jsonl",
                writer=writer,
                # Nobody reads a worker's heartbeat (the run heartbeat belongs to `run`): its file stays in the
                # private git dir and is never started as a thread.
                heartbeat=Heartbeat(Path(git_root) / HEARTBEAT_FILE),
                sandbox=make_sandbox(cfg),
                plans={planned.task["id"]: grade_plan(planned.task)},
                redactor=load_redactor(cfg["judge"]) if uses_judge(cfg) else None,
                secrets=secrets,
                keep=False,
                resuming=True,  # a retry may follow a worker that was killed: reclaim what it left for this trial
                sinks=sink_feed(cfg, base),
            )
            shared.sinks.open(writer.info)
            try:
                return _run_trial(shared, planned, tid)
            finally:
                shared.sinks.close(writer.info)
        finally:
            if not cfg.get("work_dir"):
                shutil.rmtree(work_root, ignore_errors=True)


MAX_INFRA_RETRIES = 2  # runs again of a trial that ended by an infrastructure failure (ADR 0014)


@dataclass(frozen=True)
class _Attempt:
    """What one attempt at a trial left behind: its legacy row and graders."""

    row: dict[str, Any]
    grader_results: list[GraderResult]
    test_timed_out: bool
    reason: TerminationReason
    lost: bool = False  # a container could not be shown to be gone: it may still run, so the attempt is not repeated


def classify_agent_end(runner: HarnessRunner, rc: int, timed_out: bool, stdout: str, stderr: str) -> TerminationReason:
    """Why the agent process ended: the runner's hint (when it has one) and the generic rules of `classify_agent`."""
    hint_for = getattr(runner, "termination_hint", None)
    hint = hint_for(stdout, stderr, rc) if hint_for else None
    return classify_agent(rc, timed_out, stdout, stderr, hint)


def _trial_tag(planned: _Planned) -> str:
    parts = (planned.task["id"], planned.hname, planned.model)
    return "__".join(textsafe.safe(part) for part in parts) + f"__r{planned.rep}"


def _attempt_trial(m: _Matrix, planned: _Planned, tid: str) -> _Attempt:
    """One attempt at a trial (`hbench.attempt`, with the agent) and its legacy row."""
    task, h, hname, model, rep = planned.task, planned.harness, planned.hname, planned.model, planned.rep
    runner, price = planned.runner, planned.price
    cmd = runner.command(model, task["prompt"])
    tag = _trial_tag(planned)
    run_tag = f"bench-{datetime.now().strftime('%Y%m%d%H%M%S')}-{tag}"
    cmd_env = base_env(m.cfg)
    # Pi/OpenCode/Codex send BENCH_TAG as x-litellm-tags; the ids let a harness config send them as headers too
    agent_env = dict(cmd_env, BENCH_TAG=run_tag, BENCH_RUN_ID=m.writer.info.run_id, BENCH_TRIAL_ID=tid)
    harness_env = {k: expand_env(v).replace("{run_tag}", run_tag) for k, v in h.get("env", {}).items()}
    agent_env.update(harness_env)
    secrets = list(m.secrets) + [v for v in harness_env.values() if v != run_tag]

    def beat(phase: str) -> None:
        m.heartbeat.beat(tid, phase)

    def snapshot_dir() -> Path:
        snap = m.work_root / f".{tag}.protected"
        if snap.exists():
            workspace.rmtree_inside(snap, m.work_root)
        snap.mkdir()
        return snap

    agent = attempt.AgentRun(
        runner=runner,
        command=cmd,
        env=agent_env,
        timeout=task.get("timeout", m.cfg.get("timeout", 1800)),
        logs_dir=m.logs_dir,
        tag=tag,
        secrets=secrets,
        beat=beat,
    )
    lost: list[str] = []  # why a step's container could not be shown to be gone: the trial then fails closed
    verdict = attempt.AttemptVerdict()
    container_failed = False
    try:
        request = attempt.AttemptRequest(
            task=task,
            base=m.base,
            tag=tag,
            session_name=tid,
            sandbox=m.sandbox,
            work_root=m.work_root,
            git_root=m.git_root,
            logs_dir=m.logs_dir,
            env=cmd_env,
            secrets=secrets,
            grade_plan=m.plans[task["id"]],
            make_judge=lambda: make_judge(m.cfg, secrets, m.redactor),
            snapshot_dir=snapshot_dir,
            destroy=lambda session: execution.destroy_or_warn(session, tag),
            lost=lost,
            beat=beat,
        )
        verdict = attempt.run_attempt(request, agent)
    except SandboxError as e:  # the sandbox failed inside this trial (not its config, which `make_sandbox` checks)
        print(f"warning: {tag}: the sandbox failed: {textsafe.redact(str(e), secrets)}")
        container_failed = True
    passed, grader_results, infra = verdict.passed, verdict.grader_results, verdict.infra
    rc, timed_out, t0, usage, parse_ok = agent.rc, agent.timed_out, agent.started, agent.usage, agent.parse_ok
    wall = time.time() - t0 if agent.wall is None else agent.wall
    test_to = any(r.timed_out for r in grader_results)
    if container_failed:
        reason = TerminationReason.CONTAINER_START
    elif rc is not None and (rc != 0 or timed_out):
        reason = classify_agent_end(runner, rc, timed_out, agent.stdout, agent.stderr)
    elif infra and not test_to:  # a hidden test that timed out stays a timeout
        reason = infra[0]
    else:
        reason = TerminationReason.NONE
    if passed and reason in INFRA_REASONS:  # a trial that passed is never an infrastructure error
        reason = TerminationReason.NONE

    row = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "task": task["id"],
        "harness": hname,
        "model": model,
        "rep": rep,
        "passed": passed,
        "agent_rc": rc,
        "agent_timed_out": timed_out,
        "wall_s": round(wall, 1),
        "parse_ok": parse_ok,
        "run_tag": run_tag,
        "t_start": t0,
        "t_end": t0 + wall,
        "sandboxed": m.sandbox.isolated,
        **usage,
        "cost_computed": computed_cost(usage, price) if parse_ok else None,
    }
    if reason is not TerminationReason.NONE:
        row["termination_reason"] = reason.value
    return _Attempt(row=row, grader_results=grader_results, test_timed_out=test_to, reason=reason, lost=bool(lost))


def _run_trial(m: _Matrix, planned: _Planned, tid: str) -> TrialResult:
    """One trial: an attempt, then its two result rows (`trials.jsonl` first, flushed to disk, so a crash between the
    two can only lose the legacy row)."""
    task, runner = planned.task, planned.runner
    tag = _trial_tag(planned)
    workdir = m.work_root / tag
    if m.resuming:
        m.sandbox.reclaim(tid)  # a container the killed run left running for this very trial
    for _ in range(MAX_INFRA_RETRIES):
        attempt = _attempt_trial(m, planned, tid)
        if attempt.reason not in INFRA_REASONS or attempt.lost:  # a ghost container may still run: never repeat
            break
        print(f"retry {tag} ({attempt.reason.value})", flush=True)
    else:  # every attempt so far ended by an infrastructure failure: the last one counts, whatever it was
        attempt = _attempt_trial(m, planned, tid)
    row, grader_results = attempt.row, attempt.grader_results
    m.heartbeat.beat(tid, "record")
    # Built before the legacy row is written, so a bad row cannot leave the two files out of step.
    trial = replace(
        trial_from_row_lenient(
            row,
            run_id=m.writer.info.run_id,
            suite_version=m.writer.info.suite_version,
            harness_version=runner.version(),
            test_timed_out=attempt.test_timed_out,
            graders=grader_results if task.get("graders") else None,
            warn=print,
        ),
        image_digest=m.sandbox.image_digest(),
    )
    stored = m.writer.append_once(trial)
    if stored is trial:
        m.sinks.write(trial)  # after `trials.jsonl`, which is the source of truth; a failing sink never stops the run
        locked_append(m.results_path, json.dumps(row) + "\n")
        tokens = sum(row[k] for k in ("input", "output", "reasoning", "cache_read", "cache_write"))
        print(
            f"done  {tag} passed={row['passed']} tokens={tokens}"
            f" cost={row['cost_computed'] if row['cost_computed'] is not None else row['cost_reported']}",
            flush=True,
        )
    else:  # another worker recorded this very trial first (an orchestrator retry): its record counts
        print(f"skip  {tag} (already recorded)", flush=True)
    if not m.keep:
        workspace.rmtree_inside(workdir, m.work_root)
    return stored


# ---------------------------------------------------------------- LiteLLM


def litellm_get(base_url: str, key: str, path: str, params: Mapping[str, Any]) -> Any:
    with exit_on_config_error():
        check_litellm_url(base_url)
    url = base_url.rstrip("/") + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    opener = urllib.request.build_opener(NoRedirect)
    with opener.open(req, timeout=120) as r:
        return json.loads(r.read().decode())


def judge_post(url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> bytes:
    """The one POST of the engine, for the LLM judge: `<judge.base_url>/chat/completions`. It applies the URL rule
    of `check_litellm_url` and the opener that refuses redirects (the Authorization header must not reach another
    host), and reads at most `MAX_JUDGE_REPLY_BYTES`. Raises `JudgeError` for a refused URL or an oversized reply;
    any other failure (HTTP status, timeout, connection) is raised as it is for the judge to wrap."""
    try:
        check_litellm_url(url, "judge.base_url")
    except ConfigError as e:
        raise JudgeError(str(e)) from e
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    # `timeout` alone limits each socket operation, so a server that drips the status line, the headers or the body
    # never times out. urllib gives no hook before each operation, so the whole exchange runs in a daemon thread
    # (it cannot keep the process alive) and the caller waits at most `timeout` for it.
    outcome: list[bytes | BaseException] = []
    abandoned = threading.Event()

    def exchange() -> None:
        try:
            outcome.append(_judge_exchange(request, timeout, abandoned))
        except BaseException as e:  # handed to the caller, which re-raises it
            outcome.append(e)

    worker = threading.Thread(target=exchange, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive() or not outcome:
        abandoned.set()  # the thread stops at its next read; its sockets time out on their own
        raise TimeoutError("the judge reply took too long")
    result = outcome[0]
    if isinstance(result, BaseException):
        raise result
    return result


def _judge_exchange(request: urllib.request.Request, timeout: float, abandoned: threading.Event) -> bytes:
    """Send `request` and read the reply, at most `MAX_JUDGE_REPLY_BYTES`; stops reading once `abandoned` is set."""
    chunks: list[bytes] = []
    size = 0
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as r:
            while chunk := r.read1(min(65_536, MAX_JUDGE_REPLY_BYTES + 1 - size)):  # one socket read at a time
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_JUDGE_REPLY_BYTES:
                    raise JudgeError("the judge reply is too large")
                if abandoned.is_set():
                    raise TimeoutError("the judge reply took too long")
    except urllib.error.HTTPError as e:
        e.close()  # an error status holds the socket open until it is closed
        raise
    return b"".join(chunks)


def load_redactor(judge_cfg: Mapping[str, Any]) -> Callable[[str], str] | None:
    """The redactor plugin named by `judge.redactor`, or None. Exits with the plugin's message when it fails."""
    name = judge_cfg.get("redactor")
    if not name:
        return None
    try:
        return redactor_for(name, judge_cfg)
    except PluginError as e:
        sys.exit(f"judge.redactor: {e}")


def make_judge(cfg: Mapping[str, Any], secrets: Iterable[str], plugin: Callable[[str], str] | None) -> Judge | None:
    """The judge of a run, or None when no task uses `llm_rubric`. What it is shown passes through the engine's
    secret redaction (the same `secrets` as the logs) and then `plugin`, the user's redactor. The judge is cheap: a
    trial builds its own, because the secrets of an agent's environment differ per harness."""
    return gateway_judge(cfg["judge"], secrets, plugin) if uses_judge(cfg) else None


def gateway_judge(section: Mapping[str, Any], secrets: Iterable[str], plugin: Callable[[str], str] | None) -> Judge:
    """The judge of a checked `judge` section, with the redaction of `make_judge`."""
    secret_list = list(secrets)

    def redact_for_judge(text: str) -> str:
        text = textsafe.redact(text, secret_list)
        return plugin(text) if plugin else text

    return GatewayJudge(
        base_url=expand_env(section["base_url"]),
        api_key=expand_env(section["api_key"]),
        model=section["model"],
        timeout=section.get("timeout", JUDGE_TIMEOUT),
        max_artifact_bytes=section.get("max_artifact_bytes", JUDGE_MAX_ARTIFACT_BYTES),
        redact=redact_for_judge,
        post=judge_post,
    )


def calibration_judge(cfg: Mapping[str, Any]) -> Judge:
    """The judge for `judge calibrate`: the config must have a valid `judge` section (checked here), whether or not
    a task uses it. Its redaction covers the same secrets as a run."""
    with exit_on_config_error():
        check_judge_section(cfg)
    secrets = [os.environ.get(v, "") for v in spend_key_vars(cfg)]
    return gateway_judge(cfg["judge"], secrets, load_redactor(cfg["judge"]))


def litellm_rows(base_url: str, key: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
    """Individual spend log rows. Tries /spend/logs/v2 (paginated), then legacy /spend/logs."""
    fmt = "%Y-%m-%d %H:%M:%S"
    try:
        rows: list[dict[str, Any]] = []
        page = 1
        while True:
            data = litellm_get(
                base_url,
                key,
                "/spend/logs/v2",
                {"start_date": start.strftime(fmt), "end_date": end.strftime(fmt), "page": page, "page_size": 1000},
            )
            batch = data.get("data", []) if isinstance(data, dict) else data
            rows += batch
            total_pages = data.get("total_pages", 1) if isinstance(data, dict) else 1
            if page >= total_pages or not batch:
                return rows
            page += 1
    except Exception as e:  # noqa: BLE001
        print(f"/spend/logs/v2 failed ({e}); trying legacy /spend/logs")
    data = litellm_get(
        base_url,
        key,
        "/spend/logs",
        {"start_date": start.strftime("%Y-%m-%d"), "end_date": (end).strftime("%Y-%m-%d"), "summarize": "false"},
    )
    fallback: list[dict[str, Any]] = data.get("data", []) if isinstance(data, dict) else data
    return fallback


def row_tags(r: Mapping[str, Any]) -> list[Any]:
    tags = r.get("request_tags") or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except json.JSONDecodeError:
            tags = [t.strip() for t in tags.split(",")]
    return tags if isinstance(tags, list) else []


def cmd_reconcile(args: argparse.Namespace, cfg: Mapping[str, Any], base: Path) -> None:
    lcfg = cfg.get("litellm") or sys.exit("config has no 'litellm' section")
    with exit_on_config_error():
        require_env_ref(lcfg.get("api_key"), "litellm.api_key")
    base_url, key = expand_env(lcfg["base_url"]), expand_env(lcfg["api_key"])
    if not base_url or not key:
        sys.exit("litellm.base_url / litellm.api_key empty (check env vars)")
    results_path = base / cfg.get("output_dir", "results") / "results.jsonl"
    runs = list(json_lines(results_path.read_text()))
    tagged = [r for r in runs if r.get("run_tag")]
    if not tagged:
        sys.exit("no runs with run_tag")
    start = datetime.fromtimestamp(min(r["t_start"] for r in tagged) - 3600, UTC)
    end = datetime.fromtimestamp(max(r["t_end"] for r in tagged) + 3600, UTC)
    logs = litellm_rows(base_url, key, start, end)
    by_tag: dict[Any, list[dict[str, Any]]] = {}
    for row in logs:
        for t in row_tags(row):
            by_tag.setdefault(t, []).append(row)
    matched = total = 0
    spend_by_tag = {}

    def with_spend(text: str) -> str:
        """The rows as they are now: other workers may have appended while the spend logs were read."""
        nonlocal matched, total
        current = list(json_lines(text))
        total = len(current)
        for r in current:
            hits = by_tag.get(r.get("run_tag"), [])
            if hits:
                matched += 1
                r["cost_litellm"] = sum(num(h, "spend") for h in hits)
                spend_by_tag[r["run_tag"]] = r["cost_litellm"]
                r["litellm_requests"] = len(hits)
                r["litellm_prompt_tokens"] = sum(num(h, "prompt_tokens") for h in hits)
                r["litellm_completion_tokens"] = sum(num(h, "completion_tokens") for h in hits)
        return "".join(json.dumps(r) + "\n" for r in current)

    rewrite_locked(results_path, with_spend)
    print(f"LiteLLM: {len(logs)} log rows, {matched}/{total} runs matched by tag")
    print(f"contract: {apply_gateway_costs(results_path.parent, spend_by_tag)} trials updated")
    if matched < len(tagged):
        print(
            "Unmatched runs: harness did not send x-litellm-tags, run not via LiteLLM "
            "(e.g. Cursor), or logs not written yet."
        )
    cmd_report(args, cfg, base)


# ---------------------------------------------------------------- report


def aggregate(rows: Iterable[Mapping[str, Any]], cost_source: str) -> list[dict[str, Any]]:
    """Per harness x model entries from legacy rows (the work is done over contract trials)."""
    return [asdict(entry) for entry in report.aggregate(trials_from_rows(rows), cost_source)]


def load_calibration(cfg: Mapping[str, Any], base: Path) -> Calibration | None:
    """The calibration file named by `judge.calibration` (relative to the config), or None. A file that cannot be
    read is a warning: the judges are then reported as experimental."""
    section = cfg.get("judge")
    path = section.get("calibration") if isinstance(section, Mapping) else None
    if not isinstance(path, str) or not path:
        return None
    try:
        return read_calibration(base / path)
    except ValueError as e:
        print(f"warning: {e}; judges are reported as experimental")
        return None


MAX_ONLY_SUFFIX = 100  # bytes of joined harness names kept in a file name; longer lists are hashed


def only_suffix(only: Sequence[str]) -> str:
    """The file-name part of a filtered report: names joined by `+` (not allowed in a name, so two lists never
    collide), or a short hash of them when the list would not fit in a file name. `only` is sorted."""
    if not only:
        return ""
    joined = "+".join(only)
    if len(joined.encode()) > MAX_ONLY_SUFFIX:
        joined = hashlib.sha256(joined.encode()).hexdigest()[:12]
    return f".only-{joined}"


def judged_trials(out_dir: Path, only: Sequence[str]) -> list[TrialResult]:
    """The contract trials of `out_dir`, limited to the harnesses of a filtered report."""
    trials = read_trials(out_dir)
    return [t for t in trials if t.target.harness in only] if only else trials


def cmd_report(args: argparse.Namespace, cfg: Mapping[str, Any], base: Path) -> None:
    out_dir = base / cfg.get("output_dir", "results")
    results_path = out_dir / "results.jsonl"
    if not results_path.exists():
        sys.exit(f"no results at {results_path}")
    rows = list(json_lines(results_path.read_text()))
    if not rows:
        sys.exit(f"no results in {results_path}")
    cost_source = getattr(args, "cost_source", None) or cfg.get("cost_source", "auto")
    with exit_on_config_error():
        check_cost_source(cost_source)
        within_pp, target_width = report_options(cfg)
    null_harnesses = {name for name, h in cfg.get("harnesses", {}).items() if h.get("parser") == "null"}
    trials = trials_from_rows(rows, warn=print)
    only = sorted(set(getattr(args, "report_only", None) or []))
    if only:
        known = sorted({t.target.harness for t in trials})
        unknown = [name for name in only if name not in known]
        if unknown:
            sys.exit(f"no trials for harness {', '.join(unknown)}; known harnesses: {', '.join(known)}")
        trials = [t for t in trials if t.target.harness in only]
    suffix = only_suffix(only)
    if getattr(args, "drop_saturated", False):
        trials = report.drop_saturated(trials, null_harnesses)
        if not trials:
            print("no tasks left after --drop-saturated")
            return
    table = report.aggregate(trials, cost_source, null_harnesses=null_harnesses, target_ci_width=target_width)
    report.write_csv(table, out_dir / f"summary{suffix}.csv")
    try:
        suite_kinds = {suite.name: suite.kind for suite in load_config_suites(cfg, base)}
    except SuiteError as e:
        print(f"warning: cannot read the suites ({e}); the 'By suite kind' section is skipped")
        suite_kinds = {}
    md = report.render_markdown(
        table,
        trials,
        cost_source,
        datetime.now(),
        recommend_within_pp=within_pp,
        target_ci_width=target_width,
        suite_kinds=suite_kinds,
        judged=judged_trials(out_dir, only) if isinstance(cfg.get("judge"), Mapping) else (),
        calibration=load_calibration(cfg, base),
        only=only,
    )
    (out_dir / f"summary{suffix}.md").write_text(md)
    print("\n" + md)
    print(f"saved {out_dir / f'summary{suffix}.md'} and {out_dir / f'summary{suffix}.csv'}")


# ---------------------------------------------------------------- main


def main() -> None:
    """Entry point: the single CLI in `hbench.cli` (same commands and flags as before)."""
    cli.main()


if __name__ == "__main__":
    main()
