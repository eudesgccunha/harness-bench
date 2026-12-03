"""The attempt of `suite validate --run`: its order and what a lost container does to it."""

import contextlib
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import fixtures
import harness_bench as hb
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
            return hb.run_task_attempt(self.cfg, task, self.base, self.work_root, self.git_root, "trial", solution)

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

    def test_a_container_lost_in_the_setup_step_interrupts_the_validation(self) -> None:
        task = {"id": "t", "repo": "repo", "setup": "true", "test": "true"}
        with failing_sandbox(end_step=1), self.assertRaisesRegex(SandboxError, "still listed"):
            self.attempt(task)

    def test_a_container_lost_in_a_grader_step_fails_that_grader(self) -> None:
        task = {"id": "t", "repo": "repo", "test": "true"}
        with failing_sandbox(end_step=1):
            self.assertFalse(self.attempt(task))

    def test_a_sandbox_that_cannot_be_destroyed_interrupts_the_validation(self) -> None:
        task = {"id": "t", "repo": "repo", "test": "true"}
        with failing_sandbox(destroy=True), self.assertRaisesRegex(SandboxError, "cannot remove"):
            self.attempt(task)


if __name__ == "__main__":
    unittest.main()
