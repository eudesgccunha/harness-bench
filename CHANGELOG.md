# Changelog

All notable changes are listed here. The project follows [Semantic Versioning](https://semver.org). Before 1.0.0, a minor version can break the command line, the config or the data files.

## Unreleased

## 0.1.0rc1 (pre-release, 2026-12-03)

First versioned state of the project. It is verified offline, with fake agents and a fake LiteLLM.

### Added

- `run`, `reconcile` (real cost from LiteLLM) and `report` for harness x model pairs, with cost per solved task as the main metric. Parsers for Claude Code, Codex, Pi, OpenCode, Cursor and a null control.
- A versioned data contract: `run.json` and `trials.jsonl` per run, exported as JSON Schema.
- Report statistics: Wilson intervals, pass@k, pass^k, bootstrap cost intervals, ties and the Pareto frontier.
- Graders as plugins, including artifact graders and an LLM rubric grader with calibration.
- Task suites as data, `suite list`, `suite validate` and an `exercism` importer. Example suites `examples-capability`, `examples-more` and `regression`.
- Sandboxes `docker`, `prefix` and `local-tmp`, `run --resume` and `doctor`.
- Optional sinks (`sqlite`, OTLP) and `export`.
- An API for orchestrators (`hbench.api`, `plan`, `run-trial`, `finish`).
- `compare`, `recommend`, the target file and the CI `gate`.
- An `error` trial status with a termination reason, and a rerun noise baseline.
- Cost coverage in the report for pairs where only some costs are known.
- Latency p50 and p95 in `summary.md` (columns after `Time (s)`) and in `summary.csv` (`latency_p50_s`, `latency_p95_s`, appended at the end).

### Changed

- The engine is split into modules under `hbench/`: workdir integrity, process execution, attempts, config and planning. Messages and `config_sha256` are unchanged.

### Fixed

- `reconcile` keeps the rows that other workers append while it rewrites the result files.
- `suite validate` fails a task whose container cannot be shown to be gone, and goes on with the other tasks.
- The hidden-test command is hardened.
