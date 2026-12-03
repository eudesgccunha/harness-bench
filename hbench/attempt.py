"""Attempt execution: one pass from a fresh workdir to the grading verdict.

The order is the defense: workdir, setup, baseline in a git dir outside the workdir, snapshot of the protected paths,
the change of the workdir, capture of the changes, restore, grading. `run` changes the workdir with an agent
(`AgentRun`); `suite validate --run` copies the task's solution (`CopySolution`). Retries, the heartbeat thread and
the records belong to the caller. Part of the engine, which it does not import.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from hbench import execution, textsafe, workspace
from hbench.core.models import GraderResult, TerminationReason
from hbench.graders import GradePlan
from hbench.grading import grade_trial, grader_logger
from hbench.judge import Judge
from hbench.runners import empty_usage
from hbench.runners.base import HarnessRunner
from hbench.safe_copy import safe_copy_into
from hbench.sandboxes import Sandbox, SandboxSession


class Alteration(Protocol):
    """What changes the workdir between the baseline and the grading."""

    def prepare(self, workdir: Path) -> None:
        """Runs after the setup command and before the baseline."""
        ...

    def apply(self, session: SandboxSession, workdir: Path, env_file: Path, lost: list[str] | None) -> None:
        """Change the workdir."""
        ...

    def audit(self, baseline: workspace.Baseline) -> None:
        """Keep a record of the changes, before the protected paths are restored."""
        ...


@dataclass
class AgentRun:
    """The agent of a trial. What it did stays here, also when the sandbox fails half way."""

    runner: HarnessRunner
    command: list[str]
    env: Mapping[str, str]
    timeout: float
    logs_dir: Path
    tag: str
    secrets: Sequence[str]
    beat: Callable[[str], None]
    started: float = field(default_factory=time.time)
    wall: float | None = None
    rc: int | None = None
    timed_out: bool = False
    stdout: str = ""
    stderr: str = ""
    usage: dict[str, Any] = field(default_factory=empty_usage)
    parse_ok: bool = False

    def prepare(self, workdir: Path) -> None:
        self.runner.prepare(workdir)

    def apply(self, session: SandboxSession, workdir: Path, env_file: Path, lost: list[str] | None) -> None:
        print(f"run   {self.tag}", flush=True)
        self.beat("agent")
        self.started = time.time()
        execution.write_env_file(self.env, env_file)
        try:
            self.rc, self.timed_out, self.stdout, self.stderr = execution.run_proc(
                execution.wrap(session, self.command, env_file), workdir, self.env, self.timeout
            )
        finally:
            env_file.unlink(missing_ok=True)
            # the agent's container must be gone before anything reads the workdir
            execution.end_step_or_record(session, lost)
        self.wall = time.time() - self.started
        (self.logs_dir / f"{self.tag}.agent.jsonl").write_text(textsafe.redact(self.stdout, self.secrets))
        (self.logs_dir / f"{self.tag}.agent.stderr").write_text(textsafe.redact(self.stderr, self.secrets))
        parsed = self.runner.parse_usage(self.stdout)
        self.parse_ok = parsed is not None
        self.usage = parsed or empty_usage()

    def audit(self, baseline: workspace.Baseline) -> None:
        workspace.save_diff(baseline, self.logs_dir / f"{self.tag}.diff", secrets=self.secrets)


@dataclass(frozen=True)
class CopySolution:
    """The files of a task's solution copied over the repo in place of an agent; None leaves the repo untouched."""

    solution: Path | None

    def prepare(self, workdir: Path) -> None:
        pass

    def apply(self, session: SandboxSession, workdir: Path, env_file: Path, lost: list[str] | None) -> None:
        if self.solution is not None:
            # never through a link the repo left in the workdir
            safe_copy_into(self.solution, workdir, ignore=workspace.PYCACHE)

    def audit(self, baseline: workspace.Baseline) -> None:
        pass


@dataclass(frozen=True)
class AttemptRequest:
    """Everything one attempt needs, already resolved by the caller."""

    task: Mapping[str, Any]
    base: Path
    tag: str
    """Names the workdir, the git dir, the env file and the logs."""
    session_name: str
    sandbox: Sandbox
    work_root: Path
    git_root: Path
    logs_dir: Path
    env: Mapping[str, str]
    """The environment of the setup and grader commands."""
    secrets: Sequence[str]
    grade_plan: GradePlan
    make_judge: Callable[[], Judge | None]
    snapshot_dir: Callable[[], Path]
    """Makes the empty dir, outside the workdir, for the protected paths."""
    destroy: Callable[[SandboxSession], None]
    lost: list[str] | None
    """Collects why a container could not be shown to be gone; None lets the `SandboxError` out."""
    beat: Callable[[str], None]

    @property
    def workdir(self) -> Path:
        return self.work_root / self.tag


@dataclass(frozen=True)
class AttemptVerdict:
    passed: bool = False
    grader_results: list[GraderResult] = field(default_factory=list)
    infra: list[TerminationReason] = field(default_factory=list)
    """What the grading reports as the infrastructure's fault."""


def run_attempt(request: AttemptRequest, change: Alteration) -> AttemptVerdict:
    """One attempt. The workdir is left for the caller; the sandbox session is always destroyed."""
    task, tag, workdir, lost = request.task, request.tag, request.workdir, request.lost
    request.beat("setup")
    if workdir.exists():
        workspace.rmtree_inside(workdir, request.work_root)  # a leftover of an earlier attempt
    workspace.prepare_workdir(task, request.base, workdir)
    env_file = request.work_root / f".{tag}.env"
    env_file.unlink(missing_ok=True)  # the env file of a killed run holds secrets
    passed = False
    grader_results: list[GraderResult] = []
    infra: list[TerminationReason] = []
    session = request.sandbox.create(workdir, request.session_name)
    try:
        run_for = execution.step_runner(
            session, request.logs_dir, tag, workdir, env_file, request.secrets, request.env, lost
        )
        if task.get("setup"):
            run_for("")(task["setup"], task.get("setup_timeout", 900), "setup")
        change.prepare(workdir)
        git_dir = request.git_root / f"{tag}.git"
        baseline = workspace.make_baseline(workdir, git_dir)
        snap = request.snapshot_dir()
        workspace.snapshot_protected(task, workdir, snap)
        change.apply(session, workdir, env_file, lost)
        # Captured before the protected paths are restored: an edit there must still count as a change.
        changes = workspace.UNKNOWN_CHANGES if lost else workspace.collect_changes(baseline)
        change.audit(baseline)
        workspace.rmtree_inside(git_dir, request.git_root)
        workspace.restore_protected(task, workdir, snap)
        workspace.rmtree_inside(snap, request.work_root)
        request.beat("grade")
        judge = request.make_judge()
        if not lost:  # a container that may still write to the workdir is never graded
            passed, grader_results = grade_trial(
                request.grade_plan,
                task,
                request.base,
                workdir,
                changes,
                run_for,
                judge,
                grader_logger(request.logs_dir, tag, request.secrets),
                infra,
            )
        passed = passed and not lost  # also when it was a grader's own container
    finally:
        request.destroy(session)
    return AttemptVerdict(passed, grader_results, infra)
