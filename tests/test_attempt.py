"""Attempt execution: its order, its adapters and what a lost container does to `suite validate --run`."""

import contextlib
import io
import os
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import fixtures
import harness_bench as hb
from hbench import attempt
from hbench.graders import grade_plan
from hbench.runners import runner_for
from hbench.sandboxes import SandboxError


class FailingSession:
    """A session that fails where told to; everything else goes to the real one."""

    def __init__(self, real: Any, end_step: int | None, destroy: bool) -> None:
        self._real = real
        self._fail_at = end_step
        self._fail_destroy = destroy
        self.steps = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def end_step(self) -> None:
        self.steps += 1
        if self.steps == self._fail_at:
            raise SandboxError("container still listed")

    def destroy(self) -> None:
        self._real.destroy()
        if self._fail_destroy:
            raise SandboxError("cannot remove")


class FailingSandbox:
    """A sandbox whose sessions are `FailingSession`s."""

    def __init__(self, real: Any, end_step: int | None, destroy: bool) -> None:
        self._real = real
        self._end_step = end_step
        self._destroy = destroy

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def create(self, workdir: Path, name: str) -> FailingSession:
        return FailingSession(self._real.create(workdir, name), self._end_step, self._destroy)


@contextlib.contextmanager
def failing_sandbox(end_step: int | None = None, destroy: bool = False) -> Any:
    real_make = hb.make_sandbox
    with mock.patch.object(hb, "make_sandbox", lambda cfg: FailingSandbox(real_make(cfg), end_step, destroy)):
        yield


class ValidateAttemptTests(unittest.TestCase):
    def setUp(self) -> None:
        root = fixtures.tmpdir(self)
        self.base, self.work_root, self.git_root = root / "base", root / "work", root / "git"
        for path in (self.base, self.work_root, self.git_root):
            path.mkdir()
        self.repo, self.solution = self.base / "repo", self.base / "solution"
        for path in (self.repo, self.solution):
            path.mkdir()
        self.cfg = fixtures.fake_config({})

    def attempt(self, task: dict[str, Any], solution: Path | None = None) -> bool:
        with fixtures.quiet():
            return hb.run_task_attempt(self.cfg, task, self.base, self.work_root, self.git_root, "trial", solution, [])

    def test_changes_are_captured_before_protected_paths_are_restored(self) -> None:
        (self.repo / "guard.txt").write_text("ok")
        (self.solution / "guard.txt").write_text("tampered")
        task = {
            "id": "t",
            "repo": "repo",
            "protected_paths": ["guard.txt"],
            "graders": [{"type": "diff_constraints", "forbidden": ["guard.txt"]}],
        }
        self.assertTrue(self.attempt(task))
        self.assertFalse(self.attempt(task, self.solution))

    def check(self, task: dict[str, Any], **failure: Any) -> tuple[hb.TaskCheck, str]:
        out = io.StringIO()
        task = {**task, "solution": str(self.solution)}
        with failing_sandbox(**failure), contextlib.redirect_stdout(out):
            return hb.validate_task_behavior(self.cfg, task, self.base, self.work_root), out.getvalue()

    def test_a_container_lost_in_the_setup_step_fails_the_task_with_its_own_status(self) -> None:
        task = {"id": "t", "repo": "repo", "setup": "true", "test": "true"}
        check, _ = self.check(task, end_step=1)
        self.assertEqual((check.ok, check.status), (False, "container lost"))

    def test_a_lost_container_in_the_untouched_pass_is_never_ok(self) -> None:
        # without a loss this task is ok: it fails untouched and passes with the solution
        (self.solution / "new.txt").write_text("n")
        task = {"id": "t", "repo": "repo", "test": "test -e new.txt"}
        self.assertTrue(self.check(task)[0].ok)
        with mock.patch.object(hb, "run_task_attempt", self.lose_the_untouched_pass(hb.run_task_attempt)):
            check, _ = self.check(task)
        self.assertEqual((check.ok, check.status), (False, "container lost"))

    @staticmethod
    def lose_the_untouched_pass(real: Any) -> Any:
        def attempt_once(*args: Any) -> bool:
            *rest, solution, lost = args
            if solution is None:
                lost.append("container still listed")
            return bool(real(*rest, solution, lost))

        return attempt_once

    def test_a_container_lost_in_a_grader_step_fails_the_task_with_its_own_status(self) -> None:
        task = {"id": "t", "repo": "repo", "test": "true"}
        check, _ = self.check(task, end_step=1)
        self.assertEqual((check.ok, check.status), (False, "container lost"))

    def test_a_sandbox_that_cannot_be_destroyed_only_warns(self) -> None:
        (self.solution / "new.txt").write_text("n")
        task = {"id": "t", "repo": "repo", "test": "test -e new.txt"}
        check, out = self.check(task, destroy=True)
        self.assertEqual((check.ok, check.status), (True, "ok"))
        self.assertIn("warning: could not remove the sandbox of validate-t-solution", out)


class RunAttemptTests(unittest.TestCase):
    """The interface of `hbench.attempt`, with both adapters."""

    def setUp(self) -> None:
        self.root = fixtures.tmpdir(self)
        self.base, work_root, git_root = self.root / "base", self.root / "work", self.root / "git"
        self.repo, self.solution = self.base / "repo", self.base / "solution"
        for path in (self.repo, self.solution, work_root, git_root, work_root / "logs"):
            path.mkdir(parents=True, exist_ok=True)
        (self.repo / "guard.txt").write_text("ok")
        (self.solution / "guard.txt").write_text("tampered")
        self.task = {
            "id": "t",
            "repo": "repo",
            "protected_paths": ["guard.txt"],
            "graders": [{"type": "diff_constraints", "forbidden": ["guard.txt"]}],
        }
        self.beats: list[str] = []
        self.work_root, self.git_root = work_root, git_root

    def request(self, sandbox: Any, lost: list[str] | None) -> attempt.AttemptRequest:
        snap = self.work_root / ".trial.protected"

        def snapshot_dir() -> Path:
            snap.mkdir()
            return snap

        return attempt.AttemptRequest(
            task=self.task,
            base=self.base,
            tag="trial",
            session_name="trial",
            sandbox=sandbox,
            work_root=self.work_root,
            git_root=self.git_root,
            logs_dir=self.work_root / "logs",
            env=dict(os.environ),
            secrets=[],
            grade_plan=grade_plan(self.task),
            make_judge=lambda: None,
            snapshot_dir=snapshot_dir,
            destroy=lambda session: session.destroy(),
            lost=lost,
            beat=self.beats.append,
        )

    def agent(self, command: str) -> attempt.AgentRun:
        runner = runner_for({"command": ["true"], "parser": "null"})
        return attempt.AgentRun(
            runner=runner,
            command=["sh", "-c", command],
            env=dict(os.environ),
            timeout=30,
            logs_dir=self.work_root / "logs",
            tag="trial",
            secrets=[],
            beat=self.beats.append,
        )

    def run_attempt(self, change: attempt.Alteration, sandbox: Any = None, lost: list[str] | None = None) -> Any:
        with fixtures.quiet():
            return attempt.run_attempt(self.request(sandbox or hb.make_sandbox({}), lost), change)

    def test_both_adapters_have_their_changes_captured_before_the_restore(self) -> None:
        for change in (attempt.CopySolution(self.solution), self.agent("echo tampered > guard.txt")):
            with self.subTest(adapter=type(change).__name__):
                self.assertFalse(self.run_attempt(change).passed)
                self.assertEqual((self.work_root / "trial" / "guard.txt").read_text(), "ok")

    def test_no_adapter_leaves_the_repo_untouched_and_passing(self) -> None:
        self.assertTrue(self.run_attempt(attempt.CopySolution(None)).passed)
        self.assertEqual(self.beats, ["setup", "grade"])

    def test_the_agent_adapter_records_what_the_agent_did(self) -> None:
        agent = self.agent("echo out; exit 3")
        self.run_attempt(agent)
        self.assertEqual((agent.rc, agent.timed_out, agent.stdout), (3, False, "out\n"))
        self.assertIsNotNone(agent.wall)
        self.assertEqual(self.beats, ["setup", "agent", "grade"])

    def test_with_a_lost_container_nothing_is_graded(self) -> None:
        lost: list[str] = []
        sandbox = FailingSandbox(hb.make_sandbox({}), end_step=1, destroy=False)
        verdict = self.run_attempt(self.agent("true"), sandbox, lost)
        self.assertEqual((verdict.passed, verdict.grader_results), (False, []))
        self.assertEqual(lost, ["container still listed"])


if __name__ == "__main__":
    unittest.main()
