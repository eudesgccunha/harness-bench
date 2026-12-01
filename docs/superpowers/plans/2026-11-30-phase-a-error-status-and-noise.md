# Error status and rerun noise (Phase A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `TrialStatus.ERROR` real (infrastructure failures, retried, kept out of the ranking) with a typed `termination_reason`, and show a rerun-noise baseline in `report`, `compare` and `recommend`.

**Architecture:** A closed `TerminationReason` enum is added to the contract (1.6.0). A new pure module `hbench/termination.py` classifies how an agent process ended. The engine extracts one attempt from `_run_trial`, retries `error` attempts, and records the last one. `report.aggregate` drops `error` trials from every statistic and sums their cost as `wasted_cost`. Two pure functions in `hbench/stats.py` compute the disagreement rates that `report`, `compare` and `recommend` print.

**Tech Stack:** Python 3 stdlib only ([ADR 0001](../../adr/0001-stdlib-runtime.md)), `unittest`, uv + Makefile for tooling, ruff, mypy, bandit.

**Spec:** [ADR 0014](../../adr/0014-termination-reason-and-error-status.md), [ADR 0015](../../adr/0015-rerun-noise-baseline.md), terms in `CONTEXT.md`.

## Global Constraints

- Runtime is stdlib only; no new dependency. No `shell=True`; arguments as lists; timeouts always.
- Unknown is `None`, never `0`. Unknown cause of a failure is `failed`, never `error`.
- `SCHEMA_VERSION` goes from `1.5.0` to `1.6.0`. `termination_reason` is optional; rows and trials without it stay valid and read as before.
- `error` trials leave the denominator of pass rate, cost per solved task, pass@k, pass^k, `compare`, and the paired McNemar tests. Their cost is `wasted_cost`, shown apart.
- `rerun_disagreement` and `cross_disagreement`: only `passed` and `failed` trials count. Unknown (`None`, shown `-`) below 2 reps per task or below 20 tasks with a valid pair. `--noise-margin` defaults to 3 (percentage points).
- Retry: up to 2 reruns of an `error` attempt, same `trial_id`, only the last attempt is recorded.
- New CSV columns go after the existing ones; new Markdown columns go at the end of the main table (ADR 0006 item 13). Goldens are regenerated once with `make golden-update`.
- Every task ends green on `make check` (ruff, mypy, bandit, unit, smoke). Commit on `develop` with conventional messages, no co-author or "generated with" lines.

## Review Focus

- A target whose trials are all `error`: `aggregate` must not divide by zero; the report lists it in a separate "no scored trials" line instead of the table. (Task 4)
- Old `results.jsonl` rows with no `termination_reason`: same status, same report numbers as before. (Task 1)
- An agent that exits non-zero with no recognizable infrastructure text is `failed` with `harness_crash`, never `error`. (Task 2)
- A grader that times out stays `timeout`; only a judge or provider failure in a grader is `error`. (Task 3)
- Resume of a run holding an `error` trial: it reruns, and the report counts the new record once, not both. (Task 5)
- Tasks with a single rep inside a multi-rep run: skipped by `rerun_disagreement`, and they do not count toward the 20-task minimum. (Task 6)
- Cost of discarded retry attempts is not recorded (ADR 0014 keeps the last attempt only); the gateway still bills it, it is not recorded, and `reconcile` does not attribute it. Not changed here.

---

### Task 1: Contract — `TerminationReason`, schema 1.6.0, row mapping

**Files:**
- Modify: `hbench/core/models.py` (`SCHEMA_VERSION`, new enum, `TrialResult`)
- Modify: `hbench/core/schema.py` (JSON schema for a trial: optional `termination_reason`)
- Modify: `hbench/core/convert.py` (`_status`, `trial_from_row`, `row_from_trial`, `trials_from_rows`)
- Test: `tests/test_core_models.py`, `tests/test_core_schema.py`, `tests/test_contract_output.py`

**Interfaces:**
- Produces:
  - `class TerminationReason(StrEnum)`: members `NONE="none"`, `RATE_LIMIT="rate_limit"`, `PROVIDER_ERROR="provider_error"`, `CONTAINER_START="container_start"`, `GRADER_ERROR="grader_error"`, `AGENT_TIMEOUT="agent_timeout"`, `MALFORMED_OUTPUT="malformed_output"`, `CONTEXT_OVERFLOW="context_overflow"`, `BUDGET_EXHAUSTED="budget_exhausted"`, `HARNESS_CRASH="harness_crash"`.
  - `INFRA_REASONS: frozenset[TerminationReason]` = `{RATE_LIMIT, PROVIDER_ERROR, CONTAINER_START, GRADER_ERROR}`.
  - `TrialResult.termination_reason: TerminationReason | None = None` and property `TrialResult.scored -> bool` (`status is not TrialStatus.ERROR`).
  - Legacy row key `"termination_reason"` (string, absent when `None`). `trial_from_row` reads it; a reason in `INFRA_REASONS` gives status `ERROR`, an `agent_timed_out` or `test_timed_out` gives `TIMEOUT`, else as before.
  - `trials_from_rows` keeps the last row per `(task, harness, model, rep)`.

- [ ] **Step 1: Write failing tests**
  - `test_termination_reason_round_trips`: a `TrialResult` with `termination_reason=TerminationReason.RATE_LIMIT`, status `ERROR`, survives `to_dict` / `from_dict`; `from_dict` accepts a trial dict that lacks the field and gives `termination_reason is None`.
  - `test_schema_version_is_1_6_0` asserts `SCHEMA_VERSION == "1.6.0"`; a dict with `"1.5.0"` is still accepted (same major).
  - `test_error_trial_is_not_scored`: `trial.scored is False` for `ERROR`, `True` for `PASSED`, `FAILED`, `TIMEOUT`.
  - `test_row_with_infra_reason_is_error` and `test_row_without_reason_unchanged`: row `{"passed": False, "termination_reason": "rate_limit", ...}` gives `TrialStatus.ERROR`; the same row with no key gives `FAILED`; with `agent_timed_out: True` and no reason gives `TIMEOUT`.
  - `test_row_from_trial_writes_reason`: `row_from_trial(error_trial)["termination_reason"] == "rate_limit"`; a trial without a reason has no such key.
  - `test_trials_from_rows_last_row_wins`: two rows with the same key, first `rate_limit` error then passed, give one `PASSED` trial.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_core_models tests.test_core_schema tests.test_contract_output` — Expected: FAIL (`TerminationReason` not defined).
- [ ] **Step 3: Implement** the interfaces above. Add the field to the trial JSON schema as `{"enum": [...reason values]}`, not required. Bump `SCHEMA_VERSION`. Update `_status` to `(passed, timed_out, reason)`.
- [ ] **Step 4: Run** the same command — Expected: PASS (no golden changes in this task).
- [ ] **Step 5: Commit** `feat: add termination reason and the error trial status to the data contract`

---

### Task 2: Classifier — `hbench/termination.py`

**Files:**
- Create: `hbench/termination.py`
- Modify: `hbench/runners/base.py` (optional `termination_hint` in the protocol docs and in `TemplateRunner`)
- Test: `tests/test_termination.py`

**Interfaces:**
- Consumes: `TerminationReason`, `INFRA_REASONS` (Task 1).
- Produces: `classify_agent(rc: int, timed_out: bool, stdout: str, stderr: str, hint: TerminationReason | None = None) -> TerminationReason`.
  - Order: `timed_out` → `AGENT_TIMEOUT`; a non-`None` `hint` → the hint; `rc == 0` → `NONE`; text of `stderr` then `stdout` (case-insensitive) matching `("429", "rate limit", "rate_limit", "quota")` → `RATE_LIMIT`; `("502", "503", "504", "overloaded", "connection reset", "service unavailable")` → `PROVIDER_ERROR`; `("context length", "context window", "maximum context")` → `CONTEXT_OVERFLOW`; any other non-zero `rc` → `HARNESS_CRASH`.
  - Patterns are module constants (compiled regexes: codes and phrases per reason) over stderr and the stdout tail.
  - `HarnessRunner` may define `termination_hint(self, stdout: str, stderr: str, rc: int) -> TerminationReason | None`; the engine reads it with `getattr`, so plugin runners without it keep working. `TemplateRunner.termination_hint` returns `None`.

- [ ] **Step 1: Write failing tests** in `tests/test_termination.py`:
  - `test_timeout_wins`: `classify_agent(1, True, "429", "")` is `AGENT_TIMEOUT`.
  - `test_clean_exit_is_none`: `classify_agent(0, False, "", "")` is `NONE`.
  - `test_rate_limit_text`: `classify_agent(1, False, "", "HTTP 429 Too Many Requests")` is `RATE_LIMIT`.
  - `test_provider_text`: `"503 Service Unavailable"` gives `PROVIDER_ERROR`.
  - `test_context_overflow_text`: `"maximum context length exceeded"` gives `CONTEXT_OVERFLOW`.
  - `test_unknown_nonzero_is_harness_crash_not_infra`: `classify_agent(2, False, "boom", "")` is `HARNESS_CRASH` and not in `INFRA_REASONS`.
  - `test_hint_overrides_text`: hint `MALFORMED_OUTPUT` with rate-limit text returns `MALFORMED_OUTPUT`.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_termination` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `classify_agent` and the markers; add `termination_hint` to `TemplateRunner`, and describe it in the `HarnessRunner` docstring (optional).
- [ ] **Step 4: Run** the same command — Expected: PASS.
- [ ] **Step 5: Commit** `feat: classify how an agent process ended`

---

### Task 3: Engine — extract an attempt, classify, retry

**Files:**
- Modify: `harness_bench.py` (`_run_trial`, `grade_trial`, new `_Attempt`, `_attempt_trial`)
- Modify: `hbench/sandboxes/base.py` only if `SandboxError` needs no change (it does not; `container_start` is raised by `session`/`create` as `SandboxError`)
- Test: `tests/test_run.py`, `tests/test_workspace.py`, `tests/fake_agent.py` (a mode that prints a rate-limit line and exits 1)

**Interfaces:**
- Consumes: `classify_agent` (Task 2), `TerminationReason`, `INFRA_REASONS` (Task 1), `JudgeError` from `hbench/judge.py`.
- Produces:
  - `MAX_INFRA_RETRIES = 2` in `harness_bench.py`.
  - `grade_trial(..., infra: list[TerminationReason] | None = None)`: when a grader raises `JudgeError` and `infra` is given, append `GRADER_ERROR` to it; the grader still counts as failed in the results. Without `infra`, behavior is unchanged.
  - `_attempt_trial(m: _Matrix, planned: _Planned, tid: str) -> _Attempt` holding the part of today's `_run_trial` from the sandbox session to the grading, and `_Attempt` as a frozen dataclass with the fields `row` (the legacy row dict, now with `termination_reason` when not `NONE`), `grader_results: list[GraderResult]`, `test_timed_out: bool`, `reason: TerminationReason`.
  - `_run_trial` loops `for attempt in range(1 + MAX_INFRA_RETRIES)`, stops at the first attempt whose `reason` is not in `INFRA_REASONS`, prints `retry {tag} ({reason})` before each rerun, then records the last attempt exactly as today.
  - A `SandboxError` raised while creating or using the session becomes `reason=CONTAINER_START` with `passed=False` instead of aborting the run.

- [ ] **Step 1: Behavior-preserving extraction.** Move the body into `_attempt_trial` and call it once. Run `make test` — Expected: PASS with no golden change. Commit `refactor: split one trial attempt out of _run_trial`.
- [ ] **Step 2: Write failing tests:**
  - `test_rate_limited_agent_is_retried_then_recorded_as_error`: fake agent mode always prints `429 rate limit` and exits 1; after `run`, `trials.jsonl` has one trial for the key with `status == "error"`, `termination_reason == "rate_limit"`, and the agent ran `1 + MAX_INFRA_RETRIES` times (count through a marker file the fake agent appends to).
  - `test_error_then_success_records_the_success`: fake agent fails once with 429, then succeeds; one trial, `status == "passed"`.
  - `test_unknown_crash_is_failed_not_error`: exit 2 with text `boom` gives `failed` and `harness_crash`, ran once.
  - `test_judge_failure_is_grader_error`: a task with an `llm_rubric` grader and a judge stub raising `JudgeError` gives `error` / `grader_error`.
  - `test_grader_timeout_stays_timeout`: a hidden test that exceeds `test_timeout` gives `timeout`, not `error`, ran once.
  - `test_sandbox_error_becomes_container_start_error`: a sandbox whose `create` raises `SandboxError("x")` yields an `error` trial with `container_start` and the run goes on to the next trial.
- [ ] **Step 3: Run** `python3 -m unittest tests.test_run tests.test_workspace` — Expected: the new tests FAIL.
- [ ] **Step 4: Implement** the loop, the classification call (`classify_agent(rc, timed_out, stdout, stderr, getattr(runner, "termination_hint", lambda *_: None)(stdout, stderr, rc))` — write it as a small helper, not a lambda), the `infra` out-list in `grade_trial`, and the `SandboxError` mapping.
- [ ] **Step 5: Run** `make check` — Expected: PASS.
- [ ] **Step 6: Commit** `feat: retry infrastructure failures and record them as error trials`

---

### Task 4: Metrics — `error` leaves the statistics, `wasted_cost` appears

**Files:**
- Modify: `hbench/report.py` (`aggregate`, `_pair_entry`, `write_csv`, `_table_line`, new `_no_scored_lines`, `_outcomes`, `render_markdown` header)
- Modify: `hbench/decide.py` (`null_harnesses`, `_outcomes`, `compare`, `gate`, `recommend` read only scored trials)
- Test: `tests/test_report.py`, `tests/test_decide.py`, `tests/test_golden.py` (goldens)

**Interfaces:**
- Consumes: `TrialResult.scored` (Task 1).
- Produces:
  - `aggregate(trials, cost_source, ...)` first filters `trials` to `scored`. Each entry gains `"errors": int` (count of `error` trials of the pair) and `"wasted_cost": float | None` (sum of `costs.pick(source)` over them; `None` when any is unknown, `0.0` when there are none).
  - A pair whose trials are all `error` is not in the table; it is returned by a new `report.unscored_pairs(trials) -> list[tuple[str, str, int]]` as `(harness, model, error_count)`, and the report prints them under `## No scored trials`.
  - `gate(...)` returns `ok=False` with message `"{who} has {n} error trial(s) left after retries on suite '{suite}'"` when any trial of the suite for the target is `error`; the old docstring line "`error` and `timeout` trials count as failed" becomes "`timeout` counts as failed; `error` fails the gate".
  - `compare` counts only scored trials in `_outcomes`; its docstring says so.
  - CSV and Markdown get `Errors` and `Wasted cost` columns at the end.

- [ ] **Step 1: Write failing tests:**
  - `test_error_trials_leave_pass_rate`: pair with 3 passed, 1 failed, 2 error: `runs == 4`, `solved == 3`, `pass_rate == 0.75`, `errors == 2`.
  - `test_wasted_cost_sums_error_cost`: two error trials with costs 0.10 and 0.05 give `wasted_cost == 0.15`; one unknown cost gives `None`.
  - `test_all_error_pair_is_listed_apart`: a pair with only error trials is absent from `aggregate(...)` and present in `unscored_pairs(...) == [("h", "m", 2)]`; `render_markdown` contains `## No scored trials`.
  - `test_gate_fails_closed_on_error_trial`: as above message, `ok is False`.
  - `test_compare_ignores_error_trials`: an `error` in A and `passed` in B for the same `(task, rep)` is not a gain in the McNemar counts.
  - `test_null_harness_detection_ignores_error_trials`.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_report tests.test_decide` — Expected: new tests FAIL.
- [ ] **Step 3: Implement.** Keep `aggregate` the single source: `decide` already calls it.
- [ ] **Step 4: Run** `make golden-update` once, then read the golden diff: only the two new columns (and the unchanged rows) may differ. Then `make check` — Expected: PASS.
- [ ] **Step 5: Commit** `feat: keep error trials out of the ranking and report wasted cost`

---

### Task 5: Resume reruns `error` trials; last record wins

**Files:**
- Modify: `hbench/results.py` (`RunWriter.trials`, `append_once`, `finished_trial_ids`, `read_run`, `read_trials`)
- Modify: `harness_bench.py` (`done_keys`)
- Test: `tests/test_resume.py`, `tests/test_sink_run.py`

**Interfaces:**
- Consumes: `TrialResult.scored` (Task 1), the loop from Task 3.
- Produces:
  - `RunWriter.append_once(trial)` writes when `trial_id` is absent, or when the stored trial for it is `error`; in that case it appends a new line and returns `trial`. Otherwise unchanged.
  - `RunWriter.trials()`, `read_run` and `read_trials` return one trial per `trial_id`, the last line written.
  - `RunWriter.finished_trial_ids()` excludes trials whose last record is `error`.
  - `done_keys(results_path)` excludes rows whose `termination_reason` is in `INFRA_REASONS`.

- [ ] **Step 1: Write failing tests:**
  - `test_resume_reruns_error_trial`: a run whose only trial is `error`; `run --resume` reruns it (agent ran again) and `trials()` returns one trial with the new status.
  - `test_resume_keeps_passed_trial`: a `passed` trial is skipped, as today.
  - `test_append_once_replaces_error_only`: second `append_once` of a `passed` trial with the same id after an `error` returns the new trial; after a `passed` it returns the stored one.
  - `test_report_counts_rerun_trial_once`: after the resume above, `results.jsonl` has two rows for the key; the report shows `runs == 1`.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_resume tests.test_sink_run` — Expected: new tests FAIL.
- [ ] **Step 3: Implement.** The `_cursor.ids` cache in `locked_log` must not count `error` trial ids as present; keep a separate set of ids whose last line is `error`.
- [ ] **Step 4: Run** `make check` — Expected: PASS.
- [ ] **Step 5: Commit** `feat: resume reruns error trials and the last record of a trial wins`

---

### Task 6: Noise statistics — pure functions

**Files:**
- Modify: `hbench/stats.py`
- Test: `tests/test_stats.py`

**Interfaces:**
- Produces:
  - `MIN_NOISE_TASKS = 20`.
  - `rerun_disagreement(outcomes: Mapping[str, Sequence[bool]]) -> float | None`: `outcomes` maps a task to its scored rep outcomes. For tasks with 2 or more reps, count every pair `(i, j)`, `i < j`, with different outcomes, over the total number of such pairs. `None` when fewer than `MIN_NOISE_TASKS` tasks have 2 or more reps.
  - `cross_disagreement(a: Mapping[tuple[str, int], bool], b: Mapping[tuple[str, int], bool]) -> float | None`: share of keys present in both where the values differ. `None` when fewer than `MIN_NOISE_TASKS` distinct tasks are in the shared keys.
  - `within_noise(cross: float | None, noise: float | None, margin_pp: float) -> bool`: `False` when either is `None`; else `cross - noise < margin_pp / 100`.

- [ ] **Step 1: Write failing tests:**
  - `test_rerun_disagreement_counts_pairs`: 20 tasks with `[True, False]` and nothing else gives `1.0`; 20 tasks with `[True, True]` gives `0.0`; 10 tasks `[True, False]` + 10 `[True, True]` gives `0.5`.
  - `test_rerun_disagreement_three_reps`: a task with `[True, True, False]` has 3 pairs, 2 differ; with 19 other all-equal 3-rep tasks the result is `2 / 60`.
  - `test_rerun_disagreement_unknown_below_minimum`: 19 tasks gives `None`; 20 tasks of one rep each gives `None`.
  - `test_single_rep_tasks_do_not_count_toward_minimum`: 19 two-rep tasks plus 5 one-rep tasks gives `None`.
  - `test_cross_disagreement`: 20 shared keys over 20 tasks, 4 different gives `0.2`; disjoint keys give `None`.
  - `test_within_noise`: `within_noise(0.24, 0.22, 3.0)` is `True` (0.02 < 0.03); `within_noise(0.26, 0.22, 3.0)` is `False`; any `None` gives `False`.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_stats` — Expected: FAIL.
- [ ] **Step 3: Implement** the three functions (pure, no I/O; pair counting by tallies of true and false per task, not by enumerating pairs).
- [ ] **Step 4: Run** the same command — Expected: PASS.
- [ ] **Step 5: Commit** `feat: add rerun and cross disagreement statistics`

---

### Task 7: Noise in `report`, `compare` and `recommend`

**Files:**
- Modify: `hbench/report.py` (`_pair_entry` gets `rerun_disagreement`; `Noise` column in table and CSV)
- Modify: `hbench/decide.py` (`Recommendation.noisy: tuple[str, ...]`; `compare` rows gain `cross_disagreement`, `rerun_disagreement`, `within_noise`; both renderers print them)
- Modify: `hbench/cli.py` (`--noise-margin FLOAT`, default `3.0`, on `compare` and `recommend`; pass it to `decide.compare(..., noise_margin=...)` and `decide.recommend(..., noise_margin=...)`)
- Test: `tests/test_report.py`, `tests/test_decide.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 6 functions, scored trials from Task 4.
- Produces:
  - Table entry key `"rerun_disagreement": float | None`; Markdown shows `-` for `None`, else a percent with no decimals.
  - `compare(a, b, cost_source, alpha=0.05, noise_margin=3.0)`: for each target in both runs, `cross_disagreement(outcomes_a, outcomes_b)` is the share of shared `(task, rep)` keys whose outcome differs between the runs; `noise` is the larger of the two runs' `rerun_disagreement` for that target (`None` if either is `None`); the `targets` row gets the three keys. The Markdown ranking table gets a line under it for each target with `within_noise` true: `- {name}: difference within rerun noise (cross {x:.0%}, rerun {y:.0%})`. A regression is still reported by McNemar as today; the note sits beside it.
  - `recommend(info, trials, constraints, cost_source, noise_margin=3.0)`: `noisy` lists the eligible targets, other than the pick, whose `cross_disagreement` with the pick (same `(task, rep)` keys) is within noise of the larger of the two `rerun_disagreement` values. The pick stays, and the rendered warning becomes `**Warning:** within rerun noise of {names}: the pick is not clearly better. Run more repetitions before a switch.` Tied and noisy targets are both listed; the existing tie warning is unchanged.

- [ ] **Step 1: Write failing tests:**
  - `test_report_has_noise_column`: a run with 20 tasks x 2 reps where one target flips 4 of 20 tasks gives the entry `rerun_disagreement == 0.2`; the Markdown row ends with `20%`; with one rep it shows `-`.
  - `test_compare_flags_difference_within_noise`: two runs of one target, cross 0.24, rerun 0.22 each, margin 3.0, gives `within_noise is True` and the line in the Markdown.
  - `test_compare_no_note_below_minimum_data`: fewer than 20 shared tasks gives no note and the key is `None`.
  - `test_recommend_lists_noisy_targets`: pick and a second eligible target differing in 20% of shared runs, both with rerun 20%, margin 3.0, gives `rec.noisy == ("h2/m",)` and the warning text.
  - `test_noise_margin_option`: CLI `compare RUN_A RUN_B --noise-margin 0` yields no note for the same data (`0.24 - 0.22 < 0` is false).
- [ ] **Step 2: Run** `python3 -m unittest tests.test_report tests.test_decide tests.test_cli` — Expected: new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `make golden-update`, read the diff (only the `Noise` column may change), then `make check` — Expected: PASS.
- [ ] **Step 5: Commit** `feat: show rerun noise in report, compare and recommend`

---

### Task 8: Sinks and docs

**Files:**
- Modify: `hbench/sinks/sqlite.py`, `docs/sql/schema.sql` (column `termination_reason TEXT` on `trials`; opening an existing database without it runs `ALTER TABLE trials ADD COLUMN termination_reason TEXT`)
- Modify: `hbench/sinks/otlp.py` (attribute `eval.termination_reason` only when set)
- Modify: `docs/architecture.md`, `docs/running-a-benchmark.md`, `docs/from-benchmark-to-decision.md` (error status, retry, `Noise`, `--noise-margin`), `docs/evolution-plan.md` (tick the `ERROR` item), `docs/roadmap.md` (Phase A done)
- Test: `tests/test_sqlite_sink.py`, `tests/test_otlp_sink.py`

**Interfaces:**
- Consumes: `TrialResult.termination_reason` (Task 1).
- Produces: sqlite `trials.termination_reason` (NULL when unset); span attribute `eval.termination_reason` (string). Content stays out of spans.

- [ ] **Step 1: Write failing tests:**
  - `test_sqlite_stores_termination_reason`: an `error` trial row has `termination_reason == "rate_limit"`; a trial without one has `NULL`.
  - `test_sqlite_adds_column_to_existing_database`: a database created with the 1.5.0 schema (no column) opens, takes a trial, and keeps its old rows.
  - `test_otlp_span_has_reason_only_when_set`.
- [ ] **Step 2: Run** `python3 -m unittest tests.test_sqlite_sink tests.test_otlp_sink` — Expected: FAIL.
- [ ] **Step 3: Implement** the sink changes and update the docs listed above (plain prose, no new decisions).
- [ ] **Step 4: Run** `make check` and `make docs-check` — Expected: PASS.
- [ ] **Step 5: Commit** `feat: export termination reason to sinks` and `docs: describe the error status and the noise column`
