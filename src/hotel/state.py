"""Per-app scratch data kept in .hotel/: logs, the last result, and change tracking."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

DIR = ".hotel"

# Never part of "did the app change?", whether or not git ignores them.
SKIP_DIRS = {
    DIR, ".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".tox", "dist", "build", ".next", ".turbo", ".cache",
}


def state_dir(root: Path) -> Path:
    folder = root / DIR
    folder.mkdir(exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n")  # keeps .hotel/ out of git without touching the app's .gitignore
    return folder


def logs_dir(root: Path) -> Path:
    folder = state_dir(root) / "logs"
    folder.mkdir(exist_ok=True)
    return folder


def load(root: Path) -> dict:
    try:
        data = json.loads((root / DIR / "state.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(root: Path, data: dict) -> None:
    (state_dir(root) / "state.json").write_text(json.dumps(data, indent=2) + "\n")


def write_last_run(root: Path, data: dict) -> None:
    (state_dir(root) / "last-run.json").write_text(json.dumps(data, indent=2) + "\n")


def fingerprint(root: Path) -> str:
    """A hash that changes whenever any source file in the app is added, edited or removed."""
    digest = hashlib.sha256()
    for rel in sorted(_source_files(root)):
        try:
            info = os.stat(root / rel)
            stamp = f"{info.st_mtime_ns}:{info.st_size}"
        except OSError:
            stamp = "missing"
        digest.update(f"{rel}\0{stamp}\n".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


def _source_files(root: Path) -> list[str]:
    files = _git_files(root)
    if files is None:
        files = _walk_files(root)
    return [f for f in files if not SKIP_DIRS.intersection(Path(f).parts)]


def _git_files(root: Path) -> list[str] | None:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"],
            cwd=root, capture_output=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return [p for p in out.stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def _walk_files(root: Path) -> list[str]:
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            found.append(os.path.relpath(os.path.join(folder, name), root))
    return found
