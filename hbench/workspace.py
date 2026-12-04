"""Workdir integrity: fresh copy of the task repo, hardened git, baseline, protected paths and the diff.

Part of the engine: it starts git processes on the host (ADR 0007 section 2). Nothing here runs agent or task code.
"""

import functools
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hbench.graders import Change
from hbench.textsafe import redact, safe

# Stale bytecode in a task source must not reach the workdir (a diff of the agent's work would show it).
PYCACHE = shutil.ignore_patterns("__pycache__")


def git_bin() -> str:
    """Absolute path of the git executable; exits with a clear message when it is missing."""
    return shutil.which("git") or sys.exit("git not found on PATH")


# `GIT_ALLOW_PROTOCOL` of the clone of a task repo (defense in depth, behind the suite loader). A config task is the
# user's own and may use any transport; a suite task is someone else's data and may only use `https`, so a suite can
# never clone a private local repo (`file`) or use the user's SSH keys (`ssh`).
CONFIG_GIT_PROTOCOLS = "https:ssh:file"
SUITE_GIT_PROTOCOLS = "https"
LOCAL_GIT_PROTOCOLS = "file"  # the clone from our own cache into the workdir


def git(*args: str, cwd: Path | None = None, protocols: str = CONFIG_GIT_PROTOCOLS) -> None:
    """Run git with only the transports in `protocols` allowed (`GIT_ALLOW_PROTOCOL`, so `ext::` is off too)."""
    env = {**os.environ, "GIT_ALLOW_PROTOCOL": protocols}
    subprocess.run(
        [git_bin(), *args], cwd=cwd, env=env, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True
    )


def is_git_source(src: str) -> bool:
    return src.endswith(".git") or "://" in src or src.startswith("git@") or (Path(src) / ".git").exists()


def prepare_workdir(task: Mapping[str, Any], base: Path, workdir: Path) -> None:
    """Fresh copy of the task repo, without git history.

    History is dropped on purpose: a clone at a pre-fix ref still holds the fix commit,
    and the origin remote would point back into this repo."""
    src = task["repo"]
    if not re.match(r"^(\w+://|git@)", src) and not Path(src).is_absolute():
        src = str((base / src).resolve())
    if is_git_source(src):
        cache = base / ".cache" / safe(task["id"])
        if not cache.exists():
            cache.parent.mkdir(parents=True, exist_ok=True)
            allowed = SUITE_GIT_PROTOCOLS if "suite" in task else CONFIG_GIT_PROTOCOLS
            git("clone", "--quiet", "--", src, str(cache), protocols=allowed)
        git("clone", "--quiet", "--local", "--", str(cache), str(workdir), protocols=LOCAL_GIT_PROTOCOLS)
        if task.get("ref"):
            git("-C", str(workdir), "checkout", "--quiet", "--detach", task["ref"])
        shutil.rmtree(workdir / ".git")
    else:
        shutil.copytree(src, workdir, symlinks=True, ignore=PYCACHE)


# Options of every git call on the agent's workdir, so nothing the agent leaves there can steer or hide the diff:
# no replace refs, no ignore rules from any config, no fsmonitor, no hooks, no untracked cache.
# Defense in depth: the baseline git dir is outside the workdir and its config is ours, so most of these are
# already inert. They stay on because each one closes a way to hide a change or run a command on the host if the
# first line of defense ever fails (a git dir moved into the workdir, a config written next to it, a new git default).
GIT_HARDENING = (
    "--no-replace-objects",
    "-c",
    "core.excludesFile=/dev/null",
    "-c",
    "core.attributesFile=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.untrackedCache=false",
)


# Attributes the diff must not see. `info/attributes` in the baseline git dir has the highest precedence, so with this
# line no `.gitattributes` in the workdir can change how a file is added or counted: `working-tree-encoding` would
# make `git add` fail, `-diff` or `binary` would turn counts into `-`, `text`/`eol`/`ident`/`filter` would rewrite
# the content. It works on every git version. Real binary detection (NUL bytes) is not affected.
INFO_ATTRIBUTES = "* !text !eol !crlf !working-tree-encoding !filter !ident !diff !merge !export-subst\n"
# The empty tree: with `--attr-source` git also ignores the workdir's `.gitattributes` (git 2.40 or newer).
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
MIN_GIT_FOR_ATTR_SOURCE = (2, 40)


class GitError(Exception):
    """A git call the diff depends on failed. Callers fail closed."""


@functools.cache
def git_version() -> tuple[int, int]:
    """`(major, minor)` of the git on PATH."""
    out = subprocess.run([git_bin(), "--version"], capture_output=True, text=True, check=True).stdout
    match = re.search(r"(\d+)\.(\d+)", out)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def git_env(index_file: Path | str | None = None) -> dict[str, str]:
    """Environment for the hardened git: PATH only, no user or system config, no inherited GIT_* variable.
    `index_file` is the one thing added: a throwaway index for a diff."""
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        **({"GIT_INDEX_FILE": str(index_file)} if index_file else {}),
    }


def hardened_git(
    git_dir: Path,
    work_tree: Path,
    *args: str,
    check: bool = False,
    timeout: float = 300,
    index_file: Path | str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run git against the baseline `git_dir` (outside the workdir) and the agent's `work_tree`.

    The workdir's own `.git` (config, `info/exclude`, index flags, replace refs) is never read: the agent controls
    it, and its config could run commands on the host (`core.fsmonitor`, `filter.*`, `diff.*.textconv`). Its
    `.gitattributes` files are ignored too (`info/attributes` of the git dir, see `make_baseline`)."""
    # Defense in depth: `info/attributes` already outranks the workdir's `.gitattributes`. On git 2.40 or newer
    # `--attr-source` with the empty tree adds a second layer, in case that file is ever missing or changed.
    attr_source = [f"--attr-source={EMPTY_TREE}"] if git_version() >= MIN_GIT_FOR_ATTR_SOURCE else []
    return subprocess.run(
        [
            git_bin(),
            f"--git-dir={git_dir}",
            f"--work-tree={work_tree}",
            *attr_source,
            *GIT_HARDENING,
            *args,
        ],
        cwd=work_tree,
        env=git_env(index_file),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        check=check,
        timeout=timeout,
    )


@dataclass(frozen=True)
class Baseline:
    """The state the agent starts from: a git dir outside the workdir, the workdir and the baseline commit."""

    git_dir: Path
    workdir: Path
    sha: str


def write_info_attributes(git_dir: Path | str) -> None:
    """Write `INFO_ATTRIBUTES` to `<git_dir>/info/attributes`, before the first `git add`."""
    info = Path(git_dir) / "info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "attributes").write_text(INFO_ATTRIBUTES)


def make_baseline(workdir: Path, git_dir: Path) -> Baseline:
    """Single commit with the state the agent starts from (after setup), in a git dir outside the workdir.
    Ignore rules do not apply, so files a `.gitignore` lists are part of the baseline too."""
    ident = ["-c", "user.name=harness-bench", "-c", "user.email=bench@localhost", "-c", "commit.gpgsign=false"]
    hardened_git(git_dir, workdir, "init", "--quiet", "-b", "main", check=True)
    try:
        write_info_attributes(git_dir)
    except OSError:
        pass  # `staged_diff` checks the file before every diff and fails closed when it is missing
    hardened_git(git_dir, workdir, "add", "-A", "--force", check=True)
    hardened_git(git_dir, workdir, *ident, "commit", "--quiet", "--allow-empty", "-m", "baseline", check=True)
    sha = hardened_git(git_dir, workdir, "rev-parse", "HEAD", check=True).stdout.strip()
    return Baseline(git_dir=Path(git_dir), workdir=Path(workdir), sha=sha)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def snapshot_protected(task: Mapping[str, Any], workdir: Path, snap: Path) -> None:
    """Copy protected paths out of the workdir before the agent runs. The snapshot lives
    outside the workdir, so moving git refs or deleting .git cannot alter it."""
    for rel in task.get("protected_paths", []):
        src, dst = workdir / rel, snap / rel
        if src.is_dir() and not src.is_symlink():
            shutil.copytree(src, dst, symlinks=True)
        elif src.exists() or src.is_symlink():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst, follow_symlinks=False)


def restore_protected(task: Mapping[str, Any], workdir: Path, snap: Path) -> None:
    """Undo agent edits to test infrastructure: put back the snapshot of each protected
    path and delete anything the agent added there."""
    for rel in task.get("protected_paths", []):
        target, saved = workdir / rel, snap / rel
        _remove(target)
        if saved.is_dir() and not saved.is_symlink():
            shutil.copytree(saved, target, symlinks=True)
        elif saved.exists() or saved.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(saved, target, follow_symlinks=False)


def staged_diff(baseline: Baseline, *flags: str) -> subprocess.CompletedProcess[str]:
    """`git diff --cached` of everything in the workdir (new files and ignored files included) against baseline.

    Every call builds a fresh index from the baseline commit, so flags kept in a stored index (`skip-worktree`,
    `assume-unchanged`) have no effect. Raises `GitError` when git cannot read the baseline or add the workdir:
    a diff without those files would compare the baseline with itself and show no change at all."""
    try:
        attributes_ok = (baseline.git_dir / "info" / "attributes").read_text() == INFO_ATTRIBUTES
    except OSError:
        attributes_ok = False
    if not attributes_ok:
        raise GitError("git diff failed: info/attributes of the baseline git dir is missing or changed")
    with tempfile.TemporaryDirectory(prefix="harness-bench-index-") as tmp:
        index = Path(tmp) / "index"
        git_dir, workdir = baseline.git_dir, baseline.workdir
        # Defense in depth: `add` into the fresh index would do, this also checks that the baseline sha exists.
        read = hardened_git(git_dir, workdir, "read-tree", baseline.sha, index_file=index)
        if read.returncode != 0:
            raise GitError(f"git diff failed: {read.stderr.strip()}")
        added = hardened_git(git_dir, workdir, "add", "-A", "--force", index_file=index)
        if added.returncode != 0:
            raise GitError(f"git add failed: {added.stderr.strip()}")
        # Defense in depth: the config is ours, so no external diff or textconv is set; these refuse one anyway.
        return hardened_git(
            git_dir,
            workdir,
            "diff",
            "--cached",
            "--no-ext-diff",
            "--no-textconv",
            *flags,
            baseline.sha,
            index_file=index,
        )


def nested_git_entries(workdir: Path) -> list[str]:
    """Paths (relative to the workdir) of every `.git` file, directory or link inside it. After the agent ran there
    should be none: `git add` would treat such a directory as a repository and hide what it holds."""
    found = []
    for dirpath, dirnames, filenames in os.walk(workdir):
        found += [str((Path(dirpath) / n).relative_to(workdir)) for n in (*dirnames, *filenames) if n == ".git"]
        dirnames[:] = [d for d in dirnames if d != ".git"]
    return sorted(found)


def save_diff(baseline: Baseline, path: Path, limit: int = 2_000_000, secrets: Iterable[str] = ()) -> None:
    """Everything the agent changed vs baseline, including new files (for audit). A diff that cannot be built is
    reported in the file (stderr redacted with `secrets`), never left empty."""
    nested = nested_git_entries(baseline.workdir)
    note = (
        f"nested .git: {', '.join(nested)} (changes inside them are not shown; counted as unknown)\n" if nested else ""
    )
    try:
        p = staged_diff(baseline, "--stat", "--patch")
        text = p.stdout if p.returncode == 0 else f"git diff failed:\n{p.stderr}"
    except (GitError, subprocess.SubprocessError, OSError) as e:
        text = f"{e}" if isinstance(e, GitError) else f"git diff failed: {e}"
    text = redact(note + text, secrets)
    path.write_text(text[:limit] + ("\n[truncated]" if len(text) > limit else ""))


# A path outside the workdir: `diff_constraints` treats it as forbidden, so an unreadable diff fails closed.
UNKNOWN_CHANGES = (Change(path="../unknown-changes", added=0, deleted=0),)


# What a binary file counts as: more than any `max_changed_lines`. Git prints `-` for it and gives no line count, so
# fail closed; counting it as 0 would let the agent dodge the limit with a blob.
BINARY_LINES = 10**9


def parse_numstat(text: str) -> tuple[Change, ...]:
    """Changes from `git diff --numstat -z --no-renames` output. A binary file (`-`) counts as `BINARY_LINES`."""
    changes = []
    for record in text.split("\0"):
        if not record:
            continue
        added, deleted, path = record.split("\t", 2)
        # A binary file prints `-\t-`: `deleted` stays 0 and `added` carries the whole (huge) count.
        changes.append(
            Change(
                path=path,
                added=int(added) if added.isdigit() else BINARY_LINES,
                deleted=int(deleted) if deleted.isdigit() else 0,
            )
        )
    return tuple(changes)


def collect_changes(baseline: Baseline) -> tuple[Change, ...]:
    """What the agent changed vs baseline as `Change`s (renames show as a delete and an add), for the graders.
    Fails closed with `UNKNOWN_CHANGES` when the diff is unreadable (git cannot add a file, git is too old) or the
    agent left a `.git` in the workdir."""
    if nested_git_entries(baseline.workdir):
        return UNKNOWN_CHANGES
    try:
        p = staged_diff(baseline, "--numstat", "-z", "--no-renames")
        return parse_numstat(p.stdout) if p.returncode == 0 else UNKNOWN_CHANGES
    except (GitError, subprocess.SubprocessError, OSError, ValueError):
        return UNKNOWN_CHANGES


def rmtree_inside(path: Path | str, root: Path | str) -> None:
    path, root = Path(path).resolve(), Path(root).resolve()
    if path == root or not path.is_relative_to(root):
        raise RuntimeError(f"refusing to delete {path}: outside {root}")
    shutil.rmtree(path, ignore_errors=True)
