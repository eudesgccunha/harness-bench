# Roadmap

Proposed improvements, based on good practices from [OpenBench](https://github.com/minghinmatthewlam/openbench) (O), [LiteLLM Lens CLI](https://docs.litellm.ai/docs/proxy/lens/cli) (L) and the [Hugging Face harness adapters study](https://huggingface.co/blog/harness-adapters-at-scale) (HF). Listed in suggested priority order. All of them keep the project on the Python standard library.

Each item is scheduled in a phase of the [evolution plan](evolution-plan.md):

| Item | Phase |
|---|---|
| M1 Wilson CI, M4 discrimination, M5 recommendation (text), M11 paired comparison | 2 (done, [ADR 0006](adr/0006-report-statistics.md)) |
| M5 chart (`summary.html`) | 7 (sinks) |
| M10 efficiency (tool calls) | 3 (done, [ADR 0007](adr/0007-runner-and-grader-protocols.md)) |
| M2 `validate` | 4 (done, [ADR 0008](adr/0008-suites-as-data.md): `suite validate --run`) |
| Artifact graders and LLM judge (extension of M9) | 5 (done, [ADR 0009](adr/0009-artifact-graders-and-judge.md)) |
| M12 task packs | 9 (done for Exercism; Terminal-Bench dropped, see M12) |
| M3 `null` harness | 2 (done: negative control) |
| M6 failure breakdown, M14 transcript hygiene | 1 |
| M7 provenance | 1 (versions in the contract), 6 (image digest, done) |
| M8 `doctor`, M15 egress restriction | 6 (done) |
| M9 partial credit | 3 (done, grader `score`) |
| M13 trace export | 7 |
| M16 skills axis | after 2 (needs M1, M3, M11) |

## M1. Wilson confidence interval in the report (O)

Add a `wilson95` column to `summary.md` and the CSV. With few repetitions, it shows when two pairs cannot be told apart yet.

```python
import math


def wilson_interval(solved: int, runs: int, z: float = 1.96) -> tuple[float, float]:
    """Return the Wilson score interval for a binomial proportion."""
    if runs == 0:
        return (0.0, 1.0)
    p = solved / runs
    denom = 1 + z**2 / runs
    center = (p + z**2 / (2 * runs)) / denom
    half = z * math.sqrt(p * (1 - p) / runs + z**2 / (4 * runs**2)) / denom
    return (max(0.0, center - half), min(1.0, center + half))
```

## M2. `validate` command for tasks (O)

For each task, apply the hidden tests and check that they **fail** on the untouched `ref` and **pass** with the reference solution. The solution can be a `solution_ref` field (the fix commit) or a `solution/` directory. This catches tests that accept anything or reject the right answer.

## M3. `null` harness as a negative control (O)

A built-in harness that does nothing and spends no tokens. It must score 0% on every task. Any pass means a test is too lenient.

## M4. Discrimination report and difficulty filter (O, HF)

Flag tasks that every pair solves or that no pair solves, and add `--drop-saturated`. These tasks do not separate the pairs.

## M5. Recommendation and cost-versus-quality chart (L)

- A recommendation line, as in Lens: the cheapest pair per solved task among those within N percentage points (default 5) of the best pass rate, with at least one pass.
- A `summary.html` with a cost × pass rate scatter plot (inline SVG, no dependencies).

## M6. Failure breakdown (L)

Superseded by [ADR 0014](adr/0014-termination-reason-and-error-status.md): one `termination_reason` enum replaces the classes below.

Classify each failed run as `wrong_answer` (test failed), `timeout`, `harness_error` (CLI exited with an error), `tool_misuse` (for example, it changed a protected file) or `no_change` (empty diff). Show the breakdown per pair in the report.

## M7. Provenance and reproducibility (O)

Phase 6 records the sandbox in `run.json` (`sandbox`) and the pinned image digest in each trial (`image_digest`); the CLI versions and the config hash were already there. What is left: the OS-level detail and the reasoning effort.

Record in each `results.jsonl` line: each CLI's version, the config hash, the task hash, the Docker image digest, the OS and architecture, and the reasoning effort. This makes it safe to merge results from several machines.

## M8. `doctor` command (O)

Done in Phase 6: `python3 -m hbench doctor --config C [--network]` checks the config, the variables, each CLI (in the image for `docker`), the image digest, the network and the URLs, and with `--network` the LiteLLM health and the spend key. What is left: one minimal call per matrix model.

The original idea:

A check that spends no tokens, or one minimal call:

- CLIs present in the image, with the expected versions;
- each matrix model answering on the right endpoint;
- the tag reaching LiteLLM (one cheap call, then a look at `/spend/logs`);
- the spend key holding the `get_spend_routes` permission.

## M9. Partial credit (O)

Done in Phase 3: a `hidden_tests` or `command` grader with `"score": true` reads the last `SCORE: <0.0–1.0>` line of the command's stdout as the grader score. Exit code 0 still decides pass or fail, and without the option or a score line the score is 1.0 on pass and 0.0 otherwise. Useful for large tasks with many tests. A score is only as trustworthy as the test output, which agent-written code can influence.

## M10. Efficiency metrics (HF)

Done in Phase 3: the report has `Tool calls/run` and `Tool calls/solved` next to tokens and turns (unknown when a format does not expose them). In the HF study, efficiency gains explained much of the accuracy gain.

## M11. Paired comparison between pairs

Every pair runs the same tasks, so a paired test (McNemar) can say whether pair A beats pair B, with a p-value. It is more sensitive than comparing pass rates on their own.

## M12. Imported task packs (O)

Import tasks from Exercism (MIT) and Terminal-Bench (Apache-2.0), with provenance and license per task, and report them in a tier separate from your own tasks.

Done in Phase 9 for Exercism ([ADR 0013](adr/0013-compare-recommend-gate-import.md)): `python3 -m hbench suite import exercism` reads a local clone (no network; you review the license), writes a `capability` suite with the license text and `provenance` per task, and refuses unsafe input. **Terminal-Bench is dropped** ([ADR 0013](adr/0013-compare-recommend-gate-import.md) §6): all 89 Terminal-Bench 2.0 tasks need their own image (published by date tag, not digest), every test script downloads uv, Python and pytest at verify time, the reference solutions are scripts that often use the network, and tasks carry no license or source of their own. It measures terminal and ops work, outside the coding-in-a-repo use of this benchmark, and does not fit the suite format or the network rule.

## M13. Trace export to Lens (L)

Optional: export each run as an OTLP trace (`LENS_TRACE_ENDPOINT`) with the run tag, to investigate failures in Lens. Or document how to use the Lens plugin for Claude Code and Codex inside the sandbox.

Done in Phase 7 ([ADR 0011](adr/0011-sinks-and-telemetry.md)): the `otlp` sink writes one span per trial (child of a run span, trace id = `run_id`, span id = `trial_id`) to `traces.otlp.jsonl` and, with an `endpoint`, posts it as OTLP/JSON to `<endpoint>/v1/traces`. Spans carry ids, status, model, tokens and cost, never content. What is left: the transcript of an agent inside a trace (not exported on purpose), and the Lens plugins inside the sandbox.

## M14. Transcript hygiene (O)

A `scrub` command that removes emails, home paths, hostnames and key-shaped strings from logs, and a `publish` mode that builds a shareable bundle (report and filtered results) **without** raw transcripts.

## M15. Egress restriction

Done in Phase 6 without a proxy: the `docker` sandbox runs with `--network none` by default, or on an internal Docker network (`docker network create --internal`) to which only the gateway is attached; `doctor` warns when the network is not internal ([machine-setup.md](machine-setup.md)). A per-domain allowlist (OpenSandbox, see "Why not OpenSandbox (yet)" in `HARNESS_BENCH.md`) is still open. It reduces the risk of a prompt injection leaking data.

## M16. Skills axis

Measure whether a skill or an `AGENTS.md` block changes solve rate and cost, with a no-skill control and a paired comparison. Needs M1, M3 and M11 first. Full design: [skills-axis.md](skills-axis.md).

## Backlog from MultiVerse (arXiv 2611.37957)

Phase A is done: the `error` status with retry and `termination_reason` ([ADR 0014](adr/0014-termination-reason-and-error-status.md)), and the rerun noise baseline with the `Noise` column and `--noise-margin` ([ADR 0015](adr/0015-rerun-noise-baseline.md)). Phase B has no ADR yet; each item needs one before code.

- Adapter contract test in `doctor`: unique tool-call ids, parallel calls kept, compaction keeps reasoning. The paper found eight integration bugs that scored as model failures.
- One cap of model calls per trial, equal across harnesses, counting the harness's own compaction calls.
- Backlog, no date: majority vote of 3 judge runs in `llm_rubric`; `suite audit` that compares a deterministic grader with the judge; hash of the effective prompt per trial; report by instruction category, apart from pass rate; multi-turn tasks with a reticent user simulator.
