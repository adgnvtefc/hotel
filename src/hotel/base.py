"""What a change is compared with: the commit the work started from.

Two things use it. The line at the end of a run that says how big the change is, and the
answer to "was this check already failing before the change?" (runner.compare).

The commit is found by the first rule that fits:

1. On a branch with its own commits: where the branch left `main` or `master` (this
   machine's copy or the remote's, whichever it left most recently).
2. With uncommitted changes: the last commit.
3. With commits that are not pushed: what the remote has.

If none fits (not a git repo, or nothing has changed), there is nothing to compare with.

"Already failing" is answered from memory, not by running old code again. Every run files
each check's result under git's id for the code exactly as it stood (`tree`). A later run
looks up the id of the commit it is compared with. A result is only ever found if hotel
really ran on exactly that code, in a real working folder with everything installed.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

GIT_TIMEOUT = 60
DEFAULT_BRANCHES = ("main", "master")
# Where a branch may have started, as git names it and as a person says it. Nearest wins.
STARTS = (
    ("refs/heads/main", "main"), ("refs/heads/master", "master"),
    ("refs/remotes/origin/main", "origin/main"), ("refs/remotes/origin/master", "origin/master"),
)
CHUNK = 1 << 20      # files are read this many bytes at a time when their lines are counted
LOOKED_AT = 8000     # git calls a file "not text" if it has a zero byte in this many first bytes
LARGE = 400          # added lines past which a change is called large (see report.change_lines)
RESULTS = "hotel-results.json"  # in the repo's own git folder, so every worktree of it shares one
KEPT = 500           # how many versions of the code results are kept for; the least recently used go first
MOST_NEW = 100 << 20  # bytes of new, uncommitted files past which the code's id is not worked out
GITLINK = "160000"   # how git marks a folder that is another repository (a submodule)


@dataclass
class Base:
    commit: str
    name: str  # how to say it to a person: "main", "the last commit", "origin/main"

    @property
    def said(self) -> str:
        """The name with the commit beside it, since `main` may have moved on since."""
        return f"{self.name}, commit {self.commit[:7]}"


@dataclass
class Size:
    files: int
    added: int
    removed: int

    @property
    def large(self) -> bool:
        return self.added > LARGE


def _git(root: Path, *args: str, env: dict | None = None) -> str | None:
    """A git command's output, or None if it failed (no git, not a repo, no such commit)."""
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=GIT_TIMEOUT, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.decode("utf-8", "surrogateescape").strip() if out.returncode == 0 else None


def find(root: Path) -> Base | None:
    head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD")
    if head is None:
        return None
    if _git(root, "symbolic-ref", "-q", "HEAD") not in [f"refs/heads/{name}" for name in DEFAULT_BRANCHES]:
        starts = []
        for order, (ref, name) in enumerate(STARTS):
            fork = _git(root, "merge-base", "HEAD", ref)
            since = _git(root, "rev-list", "--count", f"{fork}..HEAD") if fork and fork != head else None
            if since is not None:
                starts.append((int(since), order, Base(fork, name)))
        if starts:
            return min(starts, key=lambda start: start[:2])[2]  # the one the branch left most recently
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
    """How many lines a new file adds, counted as git counts them. A link, a folder, or a
    file that is not text (it has a zero byte in its first chunk) adds none."""
    if path.is_symlink() or not path.is_file():
        return 0
    count, last = 0, b""
    try:
        with path.open("rb") as handle:
            for number, chunk in enumerate(iter(lambda: handle.read(CHUNK), b"")):
                if number == 0 and b"\0" in chunk[:LOOKED_AT]:
                    return 0
                count, last = count + chunk.count(b"\n"), chunk[-1:]
    except OSError:
        return 0
    return count + (last not in (b"", b"\n"))  # a last line with no line break still counts


def tree(root: Path) -> str | None:
    """git's id for the code exactly as it stands in the working folder: every file git
    tracks as it is now, plus new files git does not ignore. It is the id the code would
    have if it were committed right now, so it equals a commit's id for its own code
    (`tree_of`) exactly when the folder holds that commit and nothing else.

    Nothing in the folder or the repository is touched: the id is worked out on a copy of
    git's list of staged files, and what git writes on the way goes to a folder that is
    thrown away.

    None when the id would not stand for the code, so that nothing is ever filed under it:
    - the repository holds another repository (a submodule), whose files git does not look into;
    - git was told to skip files (assume-unchanged, a sparse checkout);
    - there are more than MOST_NEW bytes of new files, which would make every run slow;
    - or git cannot do it (not a repository, a file that cannot be read).
    """
    top, index = _git(root, "rev-parse", "--show-toplevel"), _git(root, "rev-parse", "--git-path", "index")
    objects = _git(root, "rev-parse", "--git-path", "objects")
    if top is None or index is None or objects is None or _too_much_new(Path(top)):
        return None
    with tempfile.TemporaryDirectory(prefix="hotel-code-") as holder:
        copy, scratch = Path(holder) / "index", Path(holder) / "objects"
        scratch.mkdir()
        with contextlib.suppress(OSError):  # a repository with nothing staged yet has no list to copy
            shutil.copy2(root / index, copy)  # with its time: git trusts files older than its list
        also = os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES")
        env = {
            **os.environ, "GIT_INDEX_FILE": str(copy), "GIT_OBJECT_DIRECTORY": str(scratch),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": os.pathsep.join(filter(None, [str((root / objects).resolve()), also])),
        }
        whole = ("-c", "core.splitIndex=false")  # a split list of staged files would leave its shared half in .git
        if _git(Path(top), *whole, "add", "--all", env=env) is None:
            return None
        listed = _git(Path(top), *whole, "ls-files", "-s", "-v", env=env)
        if listed is None or any(_not_looked_into(line) for line in listed.splitlines()):
            return None
        return _git(Path(top), *whole, "write-tree", env=env)


def _not_looked_into(line: str) -> bool:
    """Whether a line of `git ls-files -s -v` is a file whose content git is not reading:
    a lower-case letter is assume-unchanged, S is skipped, and GITLINK is another repository."""
    flag, _, rest = line.partition(" ")
    return flag.islower() or flag == "S" or rest.startswith(GITLINK)


def _too_much_new(top: Path) -> bool:
    new = _git(top, "ls-files", "--others", "--exclude-standard", "-z")
    total = 0
    for name in filter(None, (new or "").split("\0")):
        with contextlib.suppress(OSError):
            total += os.lstat(top / name).st_size
    return total > MOST_NEW


def tree_of(root: Path, base: Base) -> str | None:
    """git's id for the code of a commit, to look results up under."""
    return _git(root, "rev-parse", "--verify", "--quiet", f"{base.commit}^{{tree}}")


def key(root: Path, suite: str, check: str) -> str | None:
    """What a check's result is filed under: the app's folder inside its repository, the
    suite and the check. Two apps in one repository never read each other's results."""
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None:
        return None
    return json.dumps([os.path.relpath(root.resolve(), Path(top).resolve()), suite, check])


def _results_file(root: Path) -> Path | None:
    folder = _git(root, "rev-parse", "--git-common-dir")
    return (root / folder).resolve() / RESULTS if folder else None


def _read(path: Path | None) -> dict:
    """Everything remembered, with anything that is not shaped as `record` writes it left out."""
    try:
        data = json.loads(path.read_text()) if path else {}
    except (OSError, ValueError):
        return {}
    good = {}
    for code, entry in data.items() if isinstance(data, dict) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("at"), str) or not isinstance(entry.get("checks"), dict):
            continue
        checks = {
            name: was for name, was in entry["checks"].items()
            if isinstance(was, dict) and isinstance(was.get("ok"), bool) and isinstance(was.get("output"), str)
        }
        used = entry.get("used")
        good[code] = {"at": entry["at"], "used": used if isinstance(used, str) else entry["at"], "checks": checks}
    return good


@contextlib.contextmanager
def _one_at_a_time(path: Path):
    """Hold the file for one reader-and-writer at a time, so two runs at once (two folders
    of one repository) never lose each other's results."""
    try:
        lock = (path.parent / (path.name + ".lock")).open("w")
    except OSError:
        yield
        return
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _write(path: Path, everything: dict) -> None:
    """Keep the KEPT most recently used, and swap the file in one step."""
    newest = sorted(everything, key=lambda each: everything[each]["used"])[-KEPT:]
    scratch = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        scratch.write_text(json.dumps({each: everything[each] for each in newest}, indent=1) + "\n")
        os.replace(scratch, path)
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            scratch.unlink()  # still there only if the swap did not happen


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def recorded(root: Path, code: str | None) -> dict:
    """What hotel found the last time it ran on exactly this code: {key: {"ok", "output"}},
    plus "at", when that run was. Empty if it never has.

    Being looked up counts as being used, so the result for `main` that every branch is
    compared with is not the one thrown away when the file is full."""
    path = _results_file(root)
    if path is None or not code:
        return {}
    with _one_at_a_time(path):
        everything = _read(path)
        entry = everything.get(code)
        if entry is None:
            return {}
        entry["used"] = _now()
        _write(path, everything)
    return {**entry["checks"], "at": entry["at"][:16]}


def record(root: Path, code: str | None, checks: dict) -> None:
    """File these results under this code's id. Results already there for other checks stay."""
    path = _results_file(root)
    checks = {name: was for name, was in checks.items() if name}
    if path is None or code is None or not checks:
        return
    with _one_at_a_time(path):
        everything = _read(path)
        now = _now()
        everything[code] = {"at": now, "used": now, "checks": {**everything.get(code, {}).get("checks", {}), **checks}}
        _write(path, everything)


def digest(text: str) -> str:
    """A short fingerprint of a check's output, to tell "the same output" from "different"
    without keeping the output itself."""
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()
