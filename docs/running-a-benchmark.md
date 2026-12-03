# Running a model × harness benchmark

This guide shows how to find which models from your LiteLLM gateway work best in each harness, mainly **Pi, OpenCode and Claude Code** (Codex is optional). It uses `harness_bench_litellm.py`, which:

- runs the same real task for every harness × model pair;
- decides success with **hidden tests**, never with the agent's own claim;
- reads the **real cost** from the LiteLLM spend logs, through one `x-litellm-tags` tag per run;
- ranks the pairs by **cost per solved task**;
- runs the agents inside the Docker sandbox, with configs generated from `LITELLM_BASE_URL`.

For machine-specific setup (macOS, Windows, corporate proxy), see [Machine setup](machine-setup.md).

## Related projects

- [OpenBench](https://github.com/minghinmatthewlam/openbench) compares coding-agent harnesses with a strict method: checker validation, a negative control, Wilson intervals, partial credit and imported tasks. It has no native LiteLLM integration, so this project uses it as a methodology reference, not as a runner.
- [LiteLLM Lens CLI](https://docs.litellm.ai/docs/proxy/lens/cli) compares models × harnesses (Claude Code, OpenCode, Pi) in a cost-versus-quality report. At the time of writing it is a private preview with no public package, and its cost is estimated from tokens.
- [LiteLLM Lens](https://docs.litellm.ai/docs/proxy/lens) runs standalone and shows agent traces. It is useful to investigate failures.

## 1. Prerequisites

- Python 3.12+ and `git`
- A working Docker installation (see [Machine setup](machine-setup.md))
- Access to LiteLLM with two keys:
  - `LITELLM_API_KEY`: the virtual key the agents use. **Create one per person, with a `max_budget`.**
  - `LITELLM_SPEND_KEY`: a key with the `get_spend_routes` permission, to read `/spend/logs`. It never reaches the agent.

## 2. Choose the models

1. List the gateway models (`GET /v1/models`) and shortlist **4 to 6** with good tool-calling support.
2. Check that each model answers on the endpoint each harness uses:

   | Harness | Endpoint | Config |
   |---|---|---|
   | Claude Code | `/v1/messages` | `ANTHROPIC_BASE_URL` |
   | Pi (Claude models) | `/v1/messages` | provider `litellm-anthropic` (`anthropic-messages`) |
   | Pi (other models) | `/v1/chat/completions` | provider `litellm` (`openai-completions`) |
   | OpenCode | `/v1/chat/completions` | provider `litellm` (`@ai-sdk/openai-compatible`) |
   | Codex | `/v1/responses` (`wire_api = "responses"`; use `"chat"` if LiteLLM does not expose it) | `model_providers.litellm` |

3. Estimate the size before running: `harnesses × models × tasks × reps`. For example, 3 × 5 × 10 × 3 = 450 runs.

Claude Code with a non-Anthropic model depends on LiteLLM translating `/v1/messages` to that provider. Confirm it in the smoke test before the full round.

## 3. Build the tasks

Follow "Choosing tasks" in `HARNESS_BENCH.md`, plus the OpenBench discipline:

- Use **real bugs that were already fixed**, with `ref` set to the commit before the fix. Use the tests from the fix commit as `hidden_tests`.
- Write the `prompt` like an issue, with no hint of the solution.
- List the tests and test configs in `protected_paths`.
- **Check each task's polarity**: the hidden tests must **fail** on the untouched `ref` and **pass** with the fix applied. Put the tasks in a suite with a `solution` directory each and run `python3 -m hbench suite validate --run --config config.json` (see [Suites](../HARNESS_BENCH.md#suites)); it reports `ok`, `trivially passing`, `solution fails` or `container lost` per task, and follows the same sandbox rule as `run`.
- **Keep two kinds of suite**: `capability` suites (hard, low pass rate) tell the pairs apart; `regression` suites (must always pass) tell you the setup works. The report adds `## By suite kind` and flags a failed regression task.
- **Try the examples first**: `config.example.json` lists `suites/regression` and `suites/examples-capability` (synthetic, stdlib only, offline). `suites/examples-more` has two more tasks, an off-by-one bugfix and a small feature; add it to `suites` to use it. `python3 -m hbench suite list --config config.json` shows them.
- **Tasks that produce artifacts** (a report, a page, a JSON file): grade them with `html_check`, `structured_output` and, when a human would read the result, `llm_rubric`. `suites/examples-artifacts` shows all three; add a `judge` section to the config and run `python3 -m hbench suite validate --run --config config.json suites/examples-artifacts`. Calibrate the judge against a sample of human scores (`python3 -m hbench judge calibrate`, see [Artifact graders and the LLM judge](../HARNESS_BENCH.md#artifact-graders-and-the-llm-judge)); until then the report marks it **experimental**. Anything the agent writes is sent to the judge after secret redaction, so write a `redactor` plugin for what only you know is sensitive.
- **Filter by difficulty**: after a pilot round, drop tasks that every pair solves or that no pair solves. They do not separate the pairs.
- Start with **8 to 15 tasks**.

## 4. Configure the matrix

```bash
cp config.litellm.example.json config.litellm.json
```

Fill `matrix` with the pairs you want. For a fair comparison:

1. **Phase A, harness effect:** the same model in all three harnesses (Claude Code × Pi × OpenCode).
2. **Phase B, model effect:** vary the models inside each harness.
3. Pin the **reasoning effort** and record it in the pair name.
4. Pin the CLI versions when building the image: `--build-arg CLAUDE_CODE_VERSION=... --build-arg PI_VERSION=... --build-arg OPENCODE_VERSION=...`.
5. Use `reps` ≥ 3.

## 5. Run

```bash
export LITELLM_BASE_URL=https://your-litellm.example.com   # no /v1
export LITELLM_API_KEY=sk-...      # agents' virtual key
export LITELLM_SPEND_KEY=sk-...    # spend reader

# 0. Offline test of the script itself
python3 tests/smoke.py

# 1. Sandbox image (once per machine) and container test
docker build -f sandbox/Dockerfile -t harness-bench-agents \
  --build-arg UID=$(id -u) --build-arg GID=$(id -g) .
python3 tests/docker_e2e.py

# 1b. Check the setup (spends nothing): config, variables, CLIs inside the image, image digest, network, URLs
python3 -m hbench doctor --config config.litellm.json            # add --network to GET the LiteLLM health and the spend key

# 2. Check the generated commands (spends nothing)
python3 harness_bench_litellm.py run --config config.litellm.json --dry-run

# 3. Smoke test: 1 repetition per harness. Check results-litellm/logs/ and that cost is not n/a
python3 harness_bench_litellm.py run --config config.litellm.json --reps 1 --only pi
python3 harness_bench_litellm.py run --config config.litellm.json --reps 1 --only claude-code opencode

# 4. Full round (a second run of the same config skips the finished tasks)
python3 harness_bench_litellm.py run --config config.litellm.json

#    If the run was killed, continue that very run: finished trials are skipped by trial_id
#    (the run id is the name of its directory under results-litellm/)
python3 harness_bench_litellm.py run --config config.litellm.json --resume RUN_ID

# 5. If LiteLLM wrote its logs late
python3 harness_bench_litellm.py reconcile --config config.litellm.json
```

**Do not use `--allow-unsandboxed` on a work machine.** The agents run without asking for approval, and the tests execute the code they wrote.

## 6. Read the results

`results-litellm/summary.md` has the ranking by cost per solved task and the per-task pass matrix.

- "Unmatched runs" or a cost of `n/a` means the tag did not reach LiteLLM. See "LiteLLM: what to check" in `HARNESS_BENCH.md`.
- With 3 repetitions, pass rates are noisy. The table shows a Wilson interval for the pass rate and a bootstrap interval for cost per solved task. Treat a gap as real only when the intervals do not overlap: pairs marked `=N` in the `Tie` column cannot be told apart.
- `pass@k` is the capability of a pair (at least one of k runs passes) and `pass^k` its consistency (all k runs pass). A large gap between them means the pair is unreliable.
- The `Recommendation` line names the cheapest pair among those close to the best pass rate. The `Paired comparison` section tells whether the best pair really beats each other pair (small `p`). The `Repetitions` section says how many reps per task would narrow the pass-rate interval to `target_ci_width`.
- Add the `null` harness (see `config.example.json`) as a negative control: if it solves any task, the hidden tests are too lenient. The `Discrimination` section lists tasks every pair solves or none solves; `report --drop-saturated` leaves the saturated ones out.
- To compare some harnesses alone, run `report --only pi opencode` (also with `--litellm`). Every figure is computed on those harnesses only, and the result goes to `summary.only-opencode+pi.md` and `.csv` next to the full `summary.md`, which is left untouched. A name with no trials is an error that lists the known harnesses. `run --only` still means "run these harnesses"; `reconcile` always writes the full report.
- A trial that failed for infrastructure reasons (rate limit, provider error, container start, grader or judge failure) has the status `error` and a `termination_reason`, not `failed`. The engine retries it up to 2 times; one that still fails is kept out of the ranking, and the report shows its cost as wasted cost. `wasted_cost` covers only the `error` trials still in the run: the attempts the engine discarded on retry are billed by the gateway but not recorded, and an `error` trial later replaced by a resume rerun no longer counts. `run --resume RUN_ID` runs the `error` trials again and appends the new record to `trials.jsonl` with the same `trial_id` (the last line of an id is the trial); finished trials are still skipped. See [ADR 0014](adr/0014-termination-reason-and-error-status.md). When any trial has a `termination_reason` other than `none`, the report adds a `## Failure reasons` section with the number of trials per target and reason, errors and failures alike.
- The `Noise` column is the rerun disagreement of a target: the share of rep pairs of the same task where one passes and the other fails. It needs at least 2 reps per task and 20 tasks with a valid pair; below that it shows `-`. A pass-rate gap smaller than this noise says little ([ADR 0015](adr/0015-rerun-noise-baseline.md)).
- Investigate failures through the `.diff` files and logs in `logs/`, and through Lens traces if you use Lens.

### Run the trials on several workers (optional)

`run` runs every trial in one process. To spread them over processes, CI jobs or pods, plan the run, run each spec anywhere and finish the run:

```bash
python3 -m hbench plan --config config.json > specs.jsonl
while read -r spec; do printf '%s\n' "$spec" | python3 -m hbench run-trial --config config.json --spec -; done < specs.jsonl   # or any orchestrator
python3 -m hbench finish --config config.json --run RUN_ID
```

Run `finish` only after every trial has ended, and `reconcile` only after `finish` (it replaces `trials.jsonl` atomically, so a worker still writing would lose its line). A spec names a trial and holds no command, prompt, path or secret; each worker uses its own copy of the config. See [Orchestrator integration](orchestrator-integration.md) and the examples in `adapters/`.

### Turn the results into a decision (optional)

Once you have two runs, `python3 -m hbench compare RUN_A RUN_B` shows the ranking diff and the targets that regressed, `python3 -m hbench recommend RUN_DIR --min-pass-rate 0.8 --write-target target.json` picks the cheapest target per solved task under your constraints and writes it as a versionable file, and `python3 -m hbench gate RUN_DIR --target target.json --min-pass-rate 0.9` fails CI when that target drops on the regression suite. `python3 -m hbench suite import exercism ...` turns a local clone of Exercism into a suite. See [From benchmark to decision](from-benchmark-to-decision.md) ([ADR 0013](adr/0013-compare-recommend-gate-import.md)).

### Send the results to a database and traces (optional)

`trials.jsonl` always holds the results. A `sinks` list in the config also sends each trial, as it finishes, to a SQLite database and to OpenTelemetry traces (see [ADR 0011](adr/0011-sinks-and-telemetry.md)):

```json
"sinks": [
  {"type": "sqlite", "path": "results/bench.sqlite"},
  {"type": "otlp", "endpoint": "https://collector:4318", "headers": {"x-key": "${OTLP_KEY}"}, "timeout": 10}
]
```

- `sqlite` creates the tables of [`sql/schema.sql`](sql/schema.sql) (the `trials` column `termination_reason` is NULL when the trial has none; a database made before that column gets it when opened, and keeps its rows); [`sql/scorecard.sql`](sql/scorecard.sql) has the queries for pass rate, pass^k and cost per success per target (an unknown cost stays NULL, never 0). `scripts/synthetic_db.py` and [`dashboards/grafana-scorecard.json`](dashboards/grafana-scorecard.json) give a Grafana dashboard (SQLite data source plugin) to try with invented data: `python3 -m scripts.synthetic_db synthetic.sqlite`.
- `otlp` always writes `<run_id>/traces.otlp.jsonl`, and posts the spans to `<endpoint>/v1/traces` when `endpoint` is set (https, or http to localhost; no redirect is followed). A span holds ids, status, model, tokens, cost and, only when the trial has one, `eval.termination_reason`, never a prompt, a response or a log. A header value must be exactly `${VAR}`.
- The `trial_id` is the same in `trials.jsonl`, in SQLite and as the id of the span. The agent also gets `BENCH_RUN_ID` and `BENCH_TRIAL_ID` in its environment.
- A sink that fails (disk full, collector down) is warned about once and left out for that run; the results are not affected. Send a finished or interrupted run again, as many times as you like, with `python3 -m hbench export --config config.json --run results/<run_id>`. SQLite upserts by `trial_id`, so a replay adds nothing and a rerun trial leaves its latest record. The OTLP file does not repeat a span either, except that a span stored as `error` is followed by a new one when the trial is rerun (readers take the last line per span id); a replay also repairs a file that holds a stale `error` span. Even so, a replay (`export`, or `--resume`) posts the spans to the collector again: deduplicating by span id is the backend's job. A sink that failed is also closed once, best effort, to release its files; a collector that failed is not sent anything again.
- The queries of `docs/sql/scorecard.sql` aggregate over every run in the database. To score one run, add `AND run_id = ?` to the `WHERE status <> 'error'` of a query (in `pass_hat_k`, inside the subquery). The queries leave `error` trials out, as the report does. An unknown cost sorts last, never first.
- Postgres, S3 or Parquet: a plugin package in the entry-point group `harness_bench.sinks` (the schema in `docs/sql/schema.sql` runs on PostgreSQL too).

## Checklist

- [ ] `python3 tests/smoke.py` passes
- [ ] `python3 tests/docker_e2e.py` passes
- [ ] `--dry-run` shows the expected commands
- [ ] the `--reps 1` smoke test shows real cost (not `n/a`) for every harness
- [ ] the virtual key has a budget
