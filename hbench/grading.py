"""Grading of a finished workdir: the graders of a task, their redacted logs and the failures of the judge."""

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from hbench import textsafe
from hbench.core.models import GraderResult, TerminationReason
from hbench.graders import Change, GradeContext, GradePlan, compose
from hbench.graders.base import LogStep, RunStep, discard_log
from hbench.judge import Judge, JudgeError, JudgeVerdict, Rubric


MAX_GRADER_LOG_CHARS = 100_000  # one write of a grader log, after redaction


def grader_logger(logs_dir: Path, tag: str, secrets: Iterable[str]) -> Callable[[str], LogStep]:
    """`log_for(stem)` for `grade_trial`: a `LogStep` that appends redacted text to `<tag>.<stem>.log` in `logs_dir`.
    The file starts empty for each trial. This is the only place a judge's `reason` is ever written."""
    secret_list = list(secrets)

    def log_for(stem: str) -> LogStep:
        path = logs_dir / f"{tag}.{textsafe.safe(stem)}.log"
        path.unlink(missing_ok=True)

        def log(text: str) -> None:
            clean = textsafe.redact(
                text, secret_list
            )  # redact the whole text first, then cut: no secret is cut in half
            if len(clean) > MAX_GRADER_LOG_CHARS:
                clean = clean[:MAX_GRADER_LOG_CHARS] + "\n[log cut]\n"
            with path.open("a") as f:
                f.write(clean)

        return log

    return log_for


def note_judge_failure(infra: list[TerminationReason]) -> None:
    if TerminationReason.GRADER_ERROR not in infra:
        infra.append(TerminationReason.GRADER_ERROR)


class _JudgeWatch:
    """A judge that reports its `JudgeError`s to `infra`, also when the grader that asked handles them itself."""

    def __init__(self, judge: Judge, infra: list[TerminationReason]) -> None:
        self.model = judge.model
        self._judge = judge
        self._infra = infra

    def score(self, rubric: Rubric, artifact: str) -> JudgeVerdict:
        try:
            return self._judge.score(rubric, artifact)
        except JudgeError:
            note_judge_failure(self._infra)
            raise


def grade_trial(
    plan: GradePlan,
    task: Mapping[str, Any],
    base: Path,
    workdir: Path,
    changes: tuple[Change, ...],
    run_for: Callable[[str], RunStep],
    judge: Judge | None = None,
    log_for: Callable[[str], LogStep] | None = None,
    infra: list[TerminationReason] | None = None,
) -> tuple[bool, list[GraderResult]]:
    """Run the task's graders over the finished workdir and compose them: `(passed, results)`.

    `run_for(prefix)` gives a grader its `run`: the engine's `run_step`, with log names starting at `prefix`.
    `log_for(stem)` gives it a redacted log file (none: the text is dropped) and `judge` the LLM judge of the run.
    A grader that raises fails (only its exception type is printed, since the message may hold agent output).
    When the judge fails (`JudgeError`, also the one a grader handles itself) and `infra` is given, `GRADER_ERROR` is
    appended to it: the grader is still counted as failed, but the trial is the infrastructure's, not the agent's."""
    results = []
    if infra is not None and judge is not None:
        judge = _JudgeWatch(judge, infra)
    for index, grader in enumerate(plan.graders):
        prefix = "" if grader.name == "hidden_tests" else f"grader-{index}-"
        ctx = GradeContext(
            workdir=workdir,
            task=task,
            base=base,
            changes=changes,
            run=run_for(prefix),
            log=log_for(f"grader-{index}-{grader.name}") if log_for else discard_log,
            judge=judge,
        )
        try:
            results.append(grader.grade(ctx))
        except Exception as e:
            if infra is not None and isinstance(e, JudgeError):
                note_judge_failure(infra)
            print(f"warning: grader {grader.name} failed with {type(e).__name__}; counted as failed")
            results.append(GraderResult(grader=grader.name, grader_version=grader.version, passed=False, score=0.0))
    passed, _ = compose(results, plan.mode, plan.weights, plan.threshold)
    return passed, results
