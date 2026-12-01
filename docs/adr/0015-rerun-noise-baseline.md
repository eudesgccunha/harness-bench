# ADR 0015: Rerun noise baseline

- Status: accepted
- Date: 2026-11-30

## Context

`compare` and `recommend` say two targets differ by a McNemar test over paired
`(task, rep)` trials ([ADR 0006](0006-report-statistics.md), [ADR 0013](0013-compare-recommend-gate-import.md)).
That test does not tell the reader how much a target disagrees with itself. The MultiVerse
benchmark (arXiv 2611.37957) measured it: the same model, task and run gave a different
outcome across two harnesses in 24.7% of cases, and across two reruns of one harness in 21.7%.
The gap was 3.0 points, so a harness difference alone proved little.

## Decision

1. **`rerun_disagreement`.** For one target, over the tasks with 2 or more valid reps, the
   share of rep pairs `(i, j)`, `i < j`, of the same task where one passes and the other
   fails. Only `passed` and `failed` trials count; `error` and `timeout` are left out
   ([ADR 0014](0014-termination-reason-and-error-status.md)).
2. **`cross_disagreement`.** For two targets, the share of `(task, rep)` pairs, present in
   both, where one passes and the other fails.
3. **Report.** `report` adds a `Noise` column with `rerun_disagreement` per target, at the end
   of the main table and of `summary.csv`, as in ADR 0006 item 13.
4. **Compare and recommend.** `compare` prints, for each target present in both runs whose
   cross value is less than `--noise-margin` percentage points above the larger rerun value
   of the two runs, a note line
   `- {name}: difference within rerun noise (cross X%, rerun Y%)`. `recommend` does not name a
   clear winner when the pick is within that margin of another eligible target, through the
   same path as the existing "the pick is not clearly better" warning; that warning names the
   targets and prints no numbers. The default margin is 3 and is a command option, not a
   constant in the code.
5. **Minimum data.** With fewer than 2 reps per task, or fewer than 20 tasks with a valid
   pair, `Noise` is unknown: the table shows `-` and the data field is `None`, never `0`. The
   noise warning does not fire.
6. **Place in code.** The calculation is a pure function in `hbench/stats.py`; `report.aggregate`
   calls it, so the report, `compare` and `recommend` never disagree.

## Consequences

- A reader sees at once whether a gap between two harnesses is larger than the gap between
  two runs of the same one.
- Runs with one rep show no noise value. The existing repetitions recommendation already
  pushes the user to more reps.
- The 3-point margin comes from one paper. It is a default to tune, so it is an option.
- Report goldens change once.
