"""Adding and changing tests through the command line, and the record of every such change.

This is the only way an AI agent is meant to change tests:

    hotel add      puts a new test into a suite
    hotel edit     changes a test; what is not given is kept, and the old version is kept
                   beside it as `<name>_old`
    hotel helpers  adds or changes files in a suite's `helpers` folder, which all its tests
                   can use; the old version is kept as `helpers_old`

There is deliberately no command that removes a test. A kept `_old` copy is removed only
once git holds it, at the next change to the same test or helpers. Every change appends
one line to `changes.txt` in the suites folder it touched, so nothing changes unseen.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import config
from .config import (
    HELPERS_DIR, LOCAL_SUITES_DIR, MANIFEST, PACKAGED_SUITES_DIR, SUITE_FILE, TEST_FILE, TIERS,
    ConfigError, builtin_suites, is_old_name,
)

CHANGES_FILE = "changes.txt"
CHANGES_HEADER = (
    "# Every test and helper file added or changed through `hotel add`, `hotel edit` and\n"
    "# `hotel helpers`, oldest first.\n"
    "# when | what | suite/test | why\n"
)
NAME_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]*"
NOT_COPIED = ("__pycache__", ".pytest_cache")  # made by running a test; not part of it
GIT_TIMEOUT = 30  # seconds


@dataclass
class NewTest:
    """What `hotel add` and `hotel edit` are given.

    `add` needs `run` and `description`. For `edit`, whatever is left as None or empty is
    kept from the current version: its command, description, timeout, times, need and files.
    """

    suite: str
    name: str
    why: str
    run: str | None = None
    description: str | None = None
    files: list[Path] = field(default_factory=list)
    remove_files: list[str] = field(default_factory=list)
    timeout: float | None = None
    times: int | None = None  # run the command this many times
    need: int | None = None   # this many of them must pass (default: all)

    def settings(self) -> dict:
        """What was given of the things a test.toml holds."""
        return {key: getattr(self, key) for key in SETTINGS}


@dataclass
class Change:
    """What was done, for printing back to whoever ran the command."""

    action: str  # "added" or "edited"
    folder: Path
    record: Path
    kept_old: Path | None = None
    cleared: list[str] = field(default_factory=list)  # older kept copies removed, git holds them
    created_suite: bool = False
    listed_in_manifest: bool = False


def add_test(root: Path, test: NewTest, shared: bool = False, tier: str = "fast") -> Change:
    """Put a new test into a suite, in the app (default) or in hotel's shared suites."""
    _validate(test)
    _check_repeat(test.settings())
    if test.run is None or test.description is None:
        raise ConfigError("a new test needs --run and --description.")
    if tier not in TIERS:
        raise ConfigError(f"tier must be one of {', '.join(TIERS)}.")
    suite_dir = _suite_dir_for_add(root, test.suite, shared)
    test_dir = suite_dir / test.name
    if test_dir.exists() or test.name in _handwritten_checks(suite_dir):
        raise ConfigError(
            f"suite '{test.suite}' already has a test named '{test.name}'. "
            f"Use `hotel edit` to change it, or pick another name."
        )

    created_suite = not (suite_dir / SUITE_FILE).is_file()
    if created_suite:
        suite_dir.mkdir(parents=True, exist_ok=True)
        (suite_dir / SUITE_FILE).write_text(
            f'description = ""  # what this suite proves about the app\ntier = "{tier}"\n'
        )
    test_dir.mkdir(parents=True)
    _write_settings(test_dir, test.settings())
    _copy_in(test_dir, test.files)
    listed = list_suite_in_manifest(root, test.suite, tier)
    record = _record(suite_dir.parent, "added", f"{test.suite}/{test.name}", test.why)
    return Change("added", test_dir, record, created_suite=created_suite, listed_in_manifest=listed)


def edit_test(root: Path, test: NewTest) -> Change:
    """Change a test. What `test` leaves out is kept; the current version is kept as `<name>_old`."""
    _validate(test)
    given = {key: value for key, value in test.settings().items() if value is not None}
    if not given and not test.files and not test.remove_files:
        raise ConfigError(
            "nothing to change: give --run, --description, --timeout, --times, --need, --file or --remove-file."
        )
    suite_dir = _suite_dir_for_edit(root, test.suite)
    test_dir = suite_dir / test.name
    if not (test_dir / TEST_FILE).is_file():
        if test.name in _handwritten_checks(suite_dir):
            raise ConfigError(
                f"'{test.name}' is written by hand as a [[check]] in {suite_dir / SUITE_FILE}, "
                f"so `hotel edit` cannot change it. Only tests that have their own folder can be edited."
            )
        raise ConfigError(
            f"suite '{test.suite}' has no test named '{test.name}' (looked in {suite_dir}). "
            f"Use `hotel add` to create it."
        )
    _check_removals(test_dir, test.files, test.remove_files)

    current = tomllib.loads((test_dir / TEST_FILE).read_text())
    staging = _stage(test_dir, test.files, test.remove_files)
    _check_repeat({**current, **given})
    _write_settings(staging, {**current, **given})
    kept_old, cleared = _swap_in(staging, test_dir)
    record = _record(
        suite_dir.parent, "edited", f"{test.suite}/{test.name}", test.why, _note(kept_old, cleared)
    )
    return Change("edited", test_dir, record, kept_old=kept_old, cleared=cleared)


def update_helpers(root: Path, suite: str, why: str, files: list[Path], remove: list[str]) -> Change:
    """Add, replace or remove files in a suite's `helpers` folder, which all its tests can use."""
    _validate_name("suite", suite)
    _validate_why(why)
    _validate_files(files)
    if not files and not remove:
        raise ConfigError("nothing to change: give --file or --remove-file.")
    suite_dir = _suite_dir_for_edit(root, suite)
    helpers = suite_dir / HELPERS_DIR
    _check_removals(helpers, files, remove)

    action = "edited" if helpers.is_dir() else "added"
    staging = _stage(helpers, files, remove)
    kept_old, cleared = _swap_in(staging, helpers)
    record = _record(suite_dir.parent, action, f"{suite}/{HELPERS_DIR}", why, _note(kept_old, cleared))
    return Change(action, helpers, record, kept_old=kept_old, cleared=cleared)


def list_suite_in_manifest(root: Path, suite: str, tier: str) -> bool:
    """Make sure the app's hotel.toml lists `suite`. Returns True if a line was added."""
    manifest = root / MANIFEST
    if any(suite in (entry.get("name"), entry.get("use")) for entry in _manifest_entries(root)):
        return False
    text = manifest.read_text().rstrip("\n")
    manifest.write_text(f'{text}\n\n[[suite]]\nname = "{suite}"\ntier = "{tier}"\n')
    return True


def shared_home() -> Path:
    """The folder new shared suites are created in: the hotel folder this command runs from."""
    extra = [Path(p) for p in os.environ.get("HOTEL_SUITES_PATH", "").split(os.pathsep) if p]
    if extra:
        return extra[0]
    repo = Path(config.__file__).resolve().parents[2]
    if (repo / LOCAL_SUITES_DIR).is_dir() and (repo / "pyproject.toml").is_file():
        return repo / LOCAL_SUITES_DIR
    raise ConfigError(_NOT_LINKED)


_NOT_LINKED = (
    "hotel is installed as a copy, so its shared suites cannot be changed from here. "
    "Install it linked to your hotel folder (`uv tool install --editable /path/to/hotel`) "
    "to add or edit shared tests."
)


# --- checking what was given --------------------------------------------------------------

def _validate(test: NewTest) -> None:
    _validate_name("suite", test.suite)
    _validate_name("test", test.name)
    if is_old_name(test.name):
        raise ConfigError("test names ending in `_old` are reserved for the kept versions of edited tests.")
    if test.name == HELPERS_DIR:
        raise ConfigError(f"`{HELPERS_DIR}` is reserved for the files a suite's tests share (`hotel helpers`).")
    _validate_why(test.why)
    for label, value in (("--run", test.run), ("--description", test.description)):
        if value is not None and not value.strip():
            raise ConfigError(f"{label} cannot be empty.")
    if test.timeout is not None and test.timeout <= 0:
        raise ConfigError("--timeout must be a positive number of seconds.")
    for label, value in (("--times", test.times), ("--need", test.need)):
        if value is not None and value < 1:
            raise ConfigError(f"{label} must be 1 or more.")
    _validate_files(test.files)


def _validate_name(label: str, value: str) -> None:
    if not re.fullmatch(NAME_PATTERN, value):
        raise ConfigError(f"{label} names may only use letters, numbers, dots, dashes and underscores.")


def _validate_why(why: str) -> None:
    if not why.strip():
        raise ConfigError("--why cannot be empty.")


def _validate_files(files: list[Path]) -> None:
    seen: set[str] = set()
    for path in files:
        if not path.is_file():
            raise ConfigError(f"--file {path}: no such file.")
        if path.name == TEST_FILE or path.name in seen:
            raise ConfigError(f"--file {path}: a test cannot hold two files named {path.name}.")
        seen.add(path.name)


def _check_removals(folder: Path, files: list[Path], remove: list[str]) -> None:
    """Every name in `remove` must be a file `folder` has, and not also be given with --file."""
    given = {path.name for path in files}
    for name in remove:
        if name in given:
            raise ConfigError(f"--remove-file {name}: the same file is also given with --file.")
        if Path(name).name != name or name == TEST_FILE or not (folder / name).is_file():
            raise ConfigError(f"--remove-file {name}: {folder.name} has no file of that name.")


# --- finding the suite --------------------------------------------------------------------

def _suite_dir_for_add(root: Path, suite: str, shared: bool) -> Path:
    for entry in _manifest_entries(root):
        if entry.get("name") == suite and "check" in entry:
            raise ConfigError(
                f"suite '{suite}' is written out inside {MANIFEST}, so it has no folder to hold "
                f"tests. Pick another suite name."
            )
    local = root / LOCAL_SUITES_DIR / suite
    has_local = (local / SUITE_FILE).is_file()
    builtins = builtin_suites()
    is_same_folder = suite in builtins and builtins[suite].resolve() == local.resolve()

    if not shared:
        if not has_local and suite in builtins:
            raise ConfigError(
                f"'{suite}' is a shared suite. Add --shared to put the test there, or pick "
                f"another suite name for a test that belongs only to this app."
            )
        return local
    if has_local and not is_same_folder:
        raise ConfigError(
            f"this app has its own suite named '{suite}', which hides any shared suite of that "
            f"name. Leave out --shared to add to the app's suite, or pick another suite name."
        )
    suite_dir = builtins.get(suite) or shared_home() / suite
    _require_linked(suite_dir)
    return suite_dir


def _suite_dir_for_edit(root: Path, suite: str) -> Path:
    local = root / LOCAL_SUITES_DIR / suite
    if (local / SUITE_FILE).is_file():
        return local
    builtins = builtin_suites()
    if suite not in builtins:
        raise ConfigError(f"no suite named '{suite}' in this app or in the shared suites.")
    _require_linked(builtins[suite])
    return builtins[suite]


def _require_linked(suite_dir: Path) -> None:
    if PACKAGED_SUITES_DIR in suite_dir.resolve().parts:
        raise ConfigError(_NOT_LINKED)


def _manifest_entries(root: Path) -> list[dict]:
    try:
        entries = tomllib.loads((root / MANIFEST).read_text()).get("suite", [])
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{MANIFEST} is not valid TOML: {error}") from error
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def _handwritten_checks(suite_dir: Path) -> set[str]:
    path = suite_dir / SUITE_FILE
    if not path.is_file():
        return set()
    try:
        checks = tomllib.loads(path.read_text()).get("check", [])
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error
    return {c["name"] for c in checks if isinstance(c, dict) and isinstance(c.get("name"), str)}


# --- writing a new version ----------------------------------------------------------------

def _stage(current: Path, files: list[Path], remove: list[str]) -> Path:
    """Build the next version of the folder `current` beside it: a copy of its files (if it
    exists), with `files` copied over them and the names in `remove` taken out.

    Built first, so a bad file cannot leave the suite without the current version.
    """
    staging = current.with_name(f".{current.name}.new")
    if staging.exists():
        shutil.rmtree(staging)
    if current.is_dir():
        shutil.copytree(current, staging, ignore=shutil.ignore_patterns(TEST_FILE, *NOT_COPIED))
    else:
        staging.mkdir(parents=True)
    _copy_in(staging, files)
    for name in remove:
        (staging / name).unlink()
    return staging


def _swap_in(staging: Path, current: Path) -> tuple[Path | None, list[str]]:
    """Put `staging` in place of `current`, keeping the current version as `<name>_old`.

    Older kept copies that git already holds, exactly as they are, are removed first: git
    history keeps them, so the copy adds nothing. Copies git does not hold yet stay.
    """
    if not current.exists():
        staging.rename(current)
        return None, []
    cleared = []
    for _, copy in _old_copies(current):
        if _held_by_git(copy):
            shutil.rmtree(copy)
            cleared.append(copy.name)
    kept_old = _next_old_name(current)
    current.rename(kept_old)
    staging.rename(current)
    return kept_old, cleared


def _old_copies(folder: Path) -> list[tuple[int, Path]]:
    """The kept copies of `folder`, numbered: `name_old` is 1, `name_old2` is 2, ..."""
    pattern = re.compile(re.escape(folder.name) + r"_old(\d*)")
    found = []
    for child in folder.parent.iterdir():
        match = pattern.fullmatch(child.name)
        if match and child.is_dir():
            found.append((int(match.group(1) or 1), child))
    return sorted(found)


def _next_old_name(folder: Path) -> Path:
    """`name_old`, or the number after the newest kept copy: `name_old2`, `name_old3`, ..."""
    number = max((n for n, _ in _old_copies(folder)), default=0) + 1
    suffix = "_old" if number == 1 else f"_old{number}"
    return folder.with_name(folder.name + suffix)


def _held_by_git(path: Path) -> bool:
    """True when `path` is committed to git and nothing in it has changed since."""
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args, "--", path.name], cwd=path.parent,
            capture_output=True, text=True, timeout=GIT_TIMEOUT,
        )

    try:
        tracked = git("ls-files")
        changed = git("status", "--porcelain", "--untracked-files=all")
    except (OSError, subprocess.TimeoutExpired):
        return False  # no git, or it hung: keep the copy
    if tracked.returncode != 0 or changed.returncode != 0:
        return False  # not inside a git repository
    return bool(tracked.stdout.strip()) and not changed.stdout.strip()


def _check_repeat(settings: dict) -> None:
    """`need` can be at most `times`, counting what the test already has and what is left out
    (times: once; need: every run). Otherwise the app's hotel.toml would stop loading."""
    times = settings.get("times") or 1
    if (settings.get("need") or times) > times:
        raise ConfigError(f"--need cannot be more than --times (the test runs {times} time{'s' if times != 1 else ''}).")


SETTINGS = ("description", "run", "timeout", "times", "need")  # what a test.toml holds, in this order


def _write_settings(folder: Path, settings: dict) -> None:
    """Write a test's test.toml. A setting that is missing or None is left out."""
    lines = []
    for key in SETTINGS:
        value = settings.get(key, "" if key == "description" else None)
        if value is not None:
            lines.append(f"{key} = {_toml_string(value.strip())}" if isinstance(value, str) else f"{key} = {value:g}")
    (folder / TEST_FILE).write_text("\n".join(lines) + "\n")


def _copy_in(folder: Path, files: list[Path]) -> None:
    for path in files:
        shutil.copy2(path, folder / path.name)


def _toml_string(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)  # JSON string escapes are valid TOML


# --- the record ---------------------------------------------------------------------------

def _note(kept_old: Path | None, cleared: list[str]) -> str:
    parts = []
    if cleared:
        parts.append(f"removed earlier copies {', '.join(cleared)} (git holds them)")
    if kept_old is not None:
        parts.append(f"old version kept as {kept_old.name}")
    return "; ".join(parts)


def _record(suites_home: Path, action: str, target: str, why: str, note: str = "") -> Path:
    path = suites_home / CHANGES_FILE
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    parts = [when, f"{action:<6}", target, " ".join(why.split())]
    if note:
        parts.append(note)
    with path.open("a") as handle:
        if handle.tell() == 0:
            handle.write(CHANGES_HEADER)
        handle.write(" | ".join(parts) + "\n")
    return path
