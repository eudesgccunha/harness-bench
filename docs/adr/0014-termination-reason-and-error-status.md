# ADR 0014: Termination reason and the `error` trial status

- Status: accepted
- Date: 2026-11-30

## Context

`TrialStatus.ERROR` exists in `hbench/core/models.py`, but nothing produces it: `_status()` in
`hbench/core/convert.py` returns `passed`, `failed` or `timeout`. A rate limit, a Docker start
failure or a judge outage therefore counts as an agent failure and lowers the ranking of a
target for a reason that is not its own. The evolution plan already says `ERROR` must stay out
of the ranking. The MultiVerse benchmark (arXiv 2611.37957) does the same: every attempt ends
with a typed reason, transient infrastructure failures are retried and never scored, and
failures the agent could have avoided count against it.

Roadmap item M6 planned a separate failure breakdown (`wrong_answer`, `harness_error`, ...).
Two parallel vocabularies would drift, so this ADR replaces it.

## Decision

1. **Boundary.** A trial is `error` only when the cause is infrastructure: provider rate
   limit, quota or 5xx from the gateway, container or sandbox start failure, or a failure of
   a grader or judge (provider or authentication error). It stays `failed` when the agent
   caused it: malformed output, refusal, context overflow, exhausted budget, a harness CLI
   crash with a healthy gateway. When the cause is unknown the trial is `failed`, never
   `error`, because `error` hides a trial from the ranking. Today `container_start` comes only
   from a `SandboxError` raised inside a trial (the Docker sandbox's trial-id check); a
   `docker run` failure with exit 125 is classified `harness_crash` (`failed`).
2. **`termination_reason`.** `TrialResult` gains an optional field with a closed enum:
   `none`, `rate_limit`, `provider_error`, `container_start`, `grader_error`, `agent_timeout`,
   `malformed_output`, `context_overflow`, `budget_exhausted`, `harness_crash`. The first four
   `rate_limit`, `provider_error`, `container_start` and `grader_error` are infrastructure and
   map to status `error`; `agent_timeout` maps to `timeout`; the rest map to `failed`. The report
   groups failures by this field and replaces the M6 breakdown.
3. **Detection.** A `HarnessRunner` may return a termination hint while it parses output
   (for example `context_overflow`); it still never starts a process ([ADR 0007](0007-runner-and-grader-protocols.md)).
   The engine classifies the rest by rule: exit code, timeout, and the output text of the agent
   step (stderr and the end of stdout), not the HTTP status the gateway logged. An unknown reason becomes `harness_crash` with status `failed`.
4. **Retry.** The engine reruns an `error` trial up to 2 times in the same run, with the same
   `trial_id`, and keeps only the last attempt. If it is still `error`, it is recorded as
   `error`. `run --resume` reruns `error` trials as well as missing ones.
5. **Metrics.** `error` trials leave the denominator of pass rate, cost per solved task,
   pass@k, pass^k and `compare`. The cost they spent is summed in `wasted_cost` and shown
   apart; it never enters the ranking. `gate` fails closed when a target has an `error` trial
   left after retries.
6. **Contract.** `SCHEMA_VERSION` goes from 1.5.0 to 1.6.0 (minor). `termination_reason` is
   optional, so rows without it stay valid. In `results.jsonl` an `error` row also carries
   `passed: false`, for readers of the old format. The `sqlite` and `otlp` sinks add the
   column and the span attribute, and `docs/sql/schema.sql` changes with them. A sink still
   never changes a result.

## Consequences

- A flaky provider no longer moves a target down the ranking, and the report shows how much
  of the run it cost.
- Classification by rule can be wrong. The default to `failed` keeps the error on the side of
  penalizing the target, which is the safe side for a benchmark that recommends a choice.
- Adapters gain one optional hint. Existing adapters keep working without it.
- Report goldens and the SQL schema change once.
- Known bias: with a persistently down judge in `any` or `weighted` grading, passing trials are
  kept and failing ones become `error` and leave the ranking, which can inflate the pass rate.
  `gate` fails closed on remaining `error` trials, and `Errors` and `wasted_cost` show them in
  the report.
