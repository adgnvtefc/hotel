"""What a change is compared with: the commit the work started from.

Two things use it. The line at the end of a run that says how big the change is, and the
answer to "was this check already failing before the change?" (see runner.compare).

The commit is found by the first rule that fits:

1. On a branch with its own commits: where the branch left `main` (or `master`).
2. With uncommitted changes: the last commit.
3. With commits that are not pushed: what the remote has.

If none fits (not a git repo, or nothing has changed), there is nothing to compare with.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

GIT_TIMEOUT = 60
DEFAULT_BRANCHES = ("main", "master")
BINARY_SNIFF = 8000  # a file with a zero byte this early is not text: it counts as a file, not as lines
LARGE = 400          # added lines past which a change is called large (see report.change_lines)
REMEMBERED = "hotel-base.json"  # in the repo's own git folder, so every worktree of it shares one


@dataclass
class Base:
    commit: str
    name: str  # how to say it to a person: "main", "the last commit", "origin/main"


@dataclass
class Size:
    files: int
    added: int
    removed: int

    @property
    def large(self) -> bool:
        return self.added > LARGE


def _git(root: Path, *args: str) -> str | None:
    """A git command's output, or None if it failed (no git, not a repo, no such commit)."""
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.decode("utf-8", "surrogateescape").strip() if out.returncode == 0 else None


def find(root: Path) -> Base | None:
    head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD")
    if head is None:
        return None
    for branch in DEFAULT_BRANCHES:
        fork = _git(root, "merge-base", "HEAD", f"refs/heads/{branch}")
        if fork and fork != head:
            return Base(fork, branch)
    if _git(root, "status", "--porcelain"):
        return Base(head, "the last commit")
    pushed = _git(root, "rev-parse", "--verify", "--quiet", "@{upstream}")
    name = _git(root, "rev-parse", "--abbrev-ref", "@{upstream}")
    fork = _git(root, "merge-base", "HEAD", pushed) if pushed else None
    if fork and fork != head:
        return Base(fork, name or "what is pushed")
    return None


def size(root: Path, base: Base) -> Size | None:
    """Files changed and lines added and removed since the base, uncommitted work included."""
    tracked = _git(root, "diff", "--numstat", base.commit, "--", ".")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", ".")
    if tracked is None or untracked is None:
        return None
    found = Size(0, 0, 0)
    for line in tracked.splitlines():
        added, removed, _ = line.split("\t", 2)
        found.files += 1
        found.added += int(added) if added.isdigit() else 0      # "-" for a file that is not text
        found.removed += int(removed) if removed.isdigit() else 0
    for name in filter(None, untracked.split("\0")):
        found.files += 1
        found.added += _lines(root / name)
    return found


def _lines(path: Path) -> int:
    try:
        data = path.read_bytes()
    except OSError:
        return 0
    return 0 if b"\0" in data[:BINARY_SNIFF] else data.count(b"\n")


@contextlib.contextmanager
def checkout(root: Path, base: Base) -> Iterator[Path | None]:
    """The app as it was at the base commit, in a temporary folder that is removed afterwards.

    Only what git tracks is there: no installed packages, no data, no `.env`. Yields None if
    the folder could not be made.
    """
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None:
        yield None
        return
    holder = Path(tempfile.mkdtemp(prefix="hotel-base-"))
    copy = holder / Path(top).name
    made = _git(root, "worktree", "add", "--detach", "--quiet", str(copy), base.commit) is not None
    try:
        yield copy / os.path.relpath(root.resolve(), Path(top).resolve()) if made else None
    finally:
        if made:
            _git(root, "worktree", "remove", "--force", str(copy))
        shutil.rmtree(holder, ignore_errors=True)
        _git(root, "worktree", "prune")


def _remembered_file(root: Path) -> Path | None:
    folder = _git(root, "rev-parse", "--git-common-dir")
    return (root / folder).resolve() / REMEMBERED if folder else None


def remembered(root: Path, base: Base) -> dict:
    """What earlier runs found at this base commit: {check key: {"ok": bool, "tail": str}}.

    A commit never changes, so a check that was run on it once is not run on it again.
    Only the current base is kept: a new base starts an empty list.
    """
    path = _remembered_file(root)
    try:
        data = json.loads(path.read_text()) if path else {}
    except (OSError, ValueError):
        return {}
    return data.get("checks", {}) if isinstance(data, dict) and data.get("commit") == base.commit else {}


def remember(root: Path, base: Base, checks: dict) -> None:
    path = _remembered_file(root)
    if path is not None:
        with contextlib.suppress(OSError):
            path.write_text(json.dumps({"commit": base.commit, "checks": checks}, indent=2) + "\n")
