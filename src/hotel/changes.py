"""Adding and replacing tests through the command line, and the record of every such change.

This is the only way an AI agent is meant to change tests:

    hotel add   puts a new test into a suite
    hotel edit  replaces a test with a new version and keeps the old one as `<name>_old`

There is deliberately no command that removes a test. Every add and edit appends one line
to `changes.txt` in the suites folder it touched, so nothing changes unseen.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import config
from .config import (
    LOCAL_SUITES_DIR, MANIFEST, PACKAGED_SUITES_DIR, SUITE_FILE, TEST_FILE, TIERS,
    ConfigError, builtin_suites, is_old_name,
)

CHANGES_FILE = "changes.txt"
CHANGES_HEADER = (
    "# Every test added or replaced through `hotel add` and `hotel edit`, oldest first.\n"
    "# when | what | suite/test | why\n"
)
NAME_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]*"


@dataclass
class NewTest:
    """What `hotel add` and `hotel edit` are given: one complete test."""

    suite: str
    name: str
    run: str
    description: str
    why: str
    files: list[Path] = field(default_factory=list)
    timeout: float | None = None


@dataclass
class Change:
    """What was done, for printing back to whoever ran the command."""

    action: str  # "added" or "edited"
    test_dir: Path
    record: Path
    kept_old: Path | None = None
    created_suite: bool = False
    listed_in_manifest: bool = False


def add_test(root: Path, test: NewTest, shared: bool = False, tier: str = "fast") -> Change:
    """Put a new test into a suite, in the app (default) or in hotel's shared suites."""
    _validate(test)
    if tier not in TIERS:
        raise ConfigError(f"tier must be one of {', '.join(TIERS)}.")
    suite_dir = _suite_dir_for_add(root, test.suite, shared)
    test_dir = suite_dir / test.name
    if test_dir.exists() or test.name in _handwritten_checks(suite_dir):
        raise ConfigError(
            f"suite '{test.suite}' already has a test named '{test.name}'. "
            f"Use `hotel edit` to replace it, or pick another name."
        )

    created_suite = not (suite_dir / SUITE_FILE).is_file()
    if created_suite:
        suite_dir.mkdir(parents=True, exist_ok=True)
        (suite_dir / SUITE_FILE).write_text(
            f'description = ""  # what this suite proves about the app\ntier = "{tier}"\n'
        )
    _write_test(test_dir, test)
    listed = list_suite_in_manifest(root, test.suite, tier)
    record = _record(suite_dir.parent, "added", test)
    return Change("added", test_dir, record, created_suite=created_suite, listed_in_manifest=listed)


def edit_test(root: Path, test: NewTest) -> Change:
    """Replace a test with a new version. The old version is kept beside it as `<name>_old`."""
    _validate(test)
    suite_dir = _suite_dir_for_edit(root, test.suite)
    test_dir = suite_dir / test.name
    if not (test_dir / TEST_FILE).is_file():
        if test.name in _handwritten_checks(suite_dir):
            raise ConfigError(
                f"'{test.name}' is written by hand as a [[check]] in {suite_dir / SUITE_FILE}, "
                f"so `hotel edit` cannot replace it. Only tests that have their own folder can be edited."
            )
        raise ConfigError(
            f"suite '{test.suite}' has no test named '{test.name}' (looked in {suite_dir}). "
            f"Use `hotel add` to create it."
        )

    old_dir = _free_old_name(test_dir)
    staging = suite_dir / f".{test.name}.new"
    if staging.exists():
        shutil.rmtree(staging)
    _write_test(staging, test)  # built first, so a bad --file cannot leave the suite without the test
    test_dir.rename(old_dir)
    staging.rename(test_dir)
    record = _record(suite_dir.parent, "edited", test, note=f"old version kept as {old_dir.name}")
    return Change("edited", test_dir, record, kept_old=old_dir)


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


def _validate(test: NewTest) -> None:
    for label, value in (("suite", test.suite), ("test", test.name)):
        if not re.fullmatch(NAME_PATTERN, value):
            raise ConfigError(f"{label} names may only use letters, numbers, dots, dashes and underscores.")
    if is_old_name(test.name):
        raise ConfigError("test names ending in `_old` are reserved for the kept versions of edited tests.")
    for label, value in (("--run", test.run), ("--description", test.description), ("--why", test.why)):
        if not value.strip():
            raise ConfigError(f"{label} cannot be empty.")
    if test.timeout is not None and test.timeout <= 0:
        raise ConfigError("--timeout must be a positive number of seconds.")
    seen: set[str] = set()
    for path in test.files:
        if not path.is_file():
            raise ConfigError(f"--file {path}: no such file.")
        if path.name == TEST_FILE or path.name in seen:
            raise ConfigError(f"--file {path}: a test cannot hold two files named {path.name}.")
        seen.add(path.name)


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


def _free_old_name(test_dir: Path) -> Path:
    """`name_old`, or `name_old2`, `name_old3`, ... when earlier versions are already kept."""
    candidate = test_dir.with_name(f"{test_dir.name}_old")
    number = 1
    while candidate.exists():
        number += 1
        candidate = test_dir.with_name(f"{test_dir.name}_old{number}")
    return candidate


def _toml_string(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)  # JSON string escapes are valid TOML


def _write_test(test_dir: Path, test: NewTest) -> None:
    test_dir.mkdir(parents=True)
    lines = [f"description = {_toml_string(test.description.strip())}", f"run = {_toml_string(test.run.strip())}"]
    if test.timeout is not None:
        lines.append(f"timeout = {test.timeout:g}")
    (test_dir / TEST_FILE).write_text("\n".join(lines) + "\n")
    for path in test.files:
        shutil.copy2(path, test_dir / path.name)


def _record(suites_home: Path, action: str, test: NewTest, note: str = "") -> Path:
    path = suites_home / CHANGES_FILE
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    why = " ".join(test.why.split())
    parts = [when, f"{action:<6}", f"{test.suite}/{test.name}", why]
    if note:
        parts.append(note)
    with path.open("a") as handle:
        if handle.tell() == 0:
            handle.write(CHANGES_HEADER)
        handle.write(" | ".join(parts) + "\n")
    return path
