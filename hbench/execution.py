"""Process execution: the sandbox wrapper, the env file, `run_proc` and the steps of a trial.

Part of the engine: with `hbench/workspace.py` it is the only code that starts processes (ADR 0007 section 2).
"""

import contextlib
import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from hbench import textsafe
from hbench.graders.base import RunStep
from hbench.sandboxes import SandboxError, SandboxSession


def wrap(session: SandboxSession, argv: list[str], env_file: Path) -> list[str]:
    """The command that runs `argv` in the trial's sandbox. Every command that executes agent or task code goes
    through here."""
    return session.argv(argv, env_file)


# Host-specific values that would break a container (host PATH, home, user, temp dir).
# The sandbox image provides its own.
HOST_ONLY_ENV = {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR"}


def write_env_file(env: Mapping[str, str], path: Path) -> None:
    """Docker --env-file format; 0600; deleted after the run."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        for k, v in env.items():
            if k not in HOST_ONLY_ENV and "\n" not in v:
                f.write(f"{k}={v}\n")


def _kill_group(pgid: int) -> None:
    """SIGKILL every process of the group. Its leader has not been reaped, so the group exists even if every
    process in it has ended (a zombie leader is still a member)."""
    os.killpg(pgid, signal.SIGKILL)


def _wait_unreaped(pid: int, timeout: float) -> bool:
    """Wait until the child `pid` has exited, without reaping it (`WNOWAIT`), so that its process group id stays
    reserved until the caller has killed the group. False when `timeout` seconds pass first."""
    deadline = time.monotonic() + timeout
    while os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is None:
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def run_proc(argv: list[str], cwd: Path | None, env: Mapping[str, str], timeout: float) -> tuple[int, bool, str, str]:
    """Run argv without a shell; return (rc, timed_out, stdout, stderr).

    The command is the leader of its own session, and its whole process group is killed when it ends or times out, so
    nothing the agent forked into the background survives into grading (ADR 0010). Output goes to private temp files,
    not pipes: a background child that still holds stdout cannot keep this call waiting. A process that leaves the
    group with `setsid` is out of reach; only a container (`end_step`) stops that."""
    with (
        tempfile.TemporaryFile("w+", errors="replace") as out_file,
        tempfile.TemporaryFile("w+", errors="replace") as err_file,
    ):
        proc = subprocess.Popen(
            argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=out_file, stderr=err_file, start_new_session=True
        )
        try:
            timed_out = not _wait_unreaped(proc.pid, timeout)
        finally:
            # The leader is not reaped yet, so its pid cannot name another process group: kill, then reap. The group
            # can be gone only if `waitid` failed because someone else reaped the leader; that error must not be
            # replaced by a lookup error.
            with contextlib.suppress(ProcessLookupError):
                _kill_group(proc.pid)
            status = proc.wait()
        rc = -1 if timed_out else status
        out_file.seek(0)
        err_file.seek(0)
        return rc, timed_out, out_file.read(), err_file.read()


def run_step(
    session: SandboxSession,
    command: str,
    env: Mapping[str, str],
    timeout: float,
    log_path: Path,
    workdir: Path,
    env_file: Path,
    secrets: Iterable[str],
    lost: list[str] | None = None,
) -> tuple[int, bool, str, str]:
    """Run a setup or grader command in the sandbox wrapper and write its redacted log (stdout, then stderr).
    Returns `(rc, timed_out, stdout, stderr)`, both redacted and kept apart: a score is only read from stdout.
    When the sandbox cannot end the step (its container is not shown to be gone), the reason goes to `lost`; without
    a `lost` list it raises `SandboxError`."""
    write_env_file(env, env_file)
    try:
        rc, to, out, err = run_proc(wrap(session, ["sh", "-c", command], env_file), workdir, env, timeout)
    finally:
        env_file.unlink(missing_ok=True)
        end_step_or_record(session, lost)
    out, err = textsafe.redact(out, secrets), textsafe.redact(err, secrets)
    log_path.write_text(out + "\n--- stderr ---\n" + err)
    return rc, to, out, err


def end_step_or_record(session: SandboxSession, lost: list[str] | None) -> None:
    """End the step of the session. A failure (a container that cannot be shown to be gone) is recorded in `lost`
    and printed, so the engine can fail the trial closed; without a `lost` list it is raised."""
    try:
        session.end_step()
    except SandboxError as e:
        if lost is None:
            raise
        print(f"warning: {e}")
        lost.append(str(e))


def destroy_or_warn(session: SandboxSession, what: str) -> None:
    """Destroy the session at the end of a trial. The verdict is already decided, so a container that cannot be
    removed is a warning."""
    try:
        session.destroy()
    except SandboxError as e:
        print(f"warning: could not remove the sandbox of {what}: {e}")


def step_runner(
    session: SandboxSession,
    logs_dir: Path,
    tag: str,
    workdir: Path,
    env_file: Path,
    secrets: Iterable[str],
    env: Mapping[str, str],
    lost: list[str] | None = None,
) -> Callable[[str], RunStep]:
    """`run_for(prefix)` for `grade_trial`: a `RunStep` that goes through `run_step` (sandbox wrapper, env allowlist,
    redacted log named `<tag>.<prefix><log name>.log` in `logs_dir`)."""
    secret_list = list(secrets)

    def run_for(prefix: str) -> RunStep:
        def run(command: str, timeout: int, log_name: str) -> tuple[int, bool, str, str]:
            log = logs_dir / f"{tag}.{prefix}{textsafe.safe(log_name)}.log"
            return run_step(session, command, env, timeout, log, workdir, env_file, secret_list, lost)

        return run

    return run_for
