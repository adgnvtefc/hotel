"""Git adapter: hooks that run hotel before a commit (fast tier) and before a push (full tier).

This is the adapter that covers everyone: a commit made by a person, by Claude, or by any
other AI tool goes through the same check.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

from .. import report
from ..config import ConfigError, find_app_root, load_app
from ..runner import run

MARKER = "# hotel:managed"
STAGES = {"pre-commit": "fast", "pre-push": "full"}


def _git(root: Path, *args: str) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    except OSError as error:
        raise ConfigError(f"git is not available: {error}") from error
    if out.returncode != 0:
        raise ConfigError(f"{root} is not inside a git repository. Run `git init` first.")
    return out.stdout.strip()


def install(root: Path) -> str:
    hooks_dir = (root / _git(root, "rev-parse", "--git-path", "hooks")).resolve()
    top = Path(_git(root, "rev-parse", "--show-toplevel")).resolve()
    rel = os.path.relpath(root.resolve(), top)
    hooks_dir.mkdir(parents=True, exist_ok=True)

    messages = []
    for stage, tier in STAGES.items():
        path = hooks_dir / stage
        if path.exists() and MARKER not in path.read_text(errors="replace"):
            messages.append(
                f"git: {stage} already has a hook that hotel did not write, so it was left "
                f"alone. Add this line to it yourself: hotel hook git {stage}"
            )
            continue
        path.write_text(_script(stage, rel))
        path.chmod(0o755)
        messages.append(f"git: {stage} hook installed (runs the {tier} tier)")
    return "\n".join(messages)


def _script(stage: str, rel: str) -> str:
    return f"""#!/bin/sh
{MARKER} (written by `hotel install git`; safe to delete)
if ! command -v hotel >/dev/null 2>&1; then
  echo "hotel: not installed on this machine, skipping checks" >&2
  exit 0
fi
cd "$(git rev-parse --show-toplevel)"/{shlex.quote(rel)} || exit 0
exec hotel hook git {stage}
"""


def hook(stage: str) -> int:
    if stage not in STAGES:
        raise ConfigError(f"unknown git stage '{stage}' (expected {' or '.join(STAGES)}).")
    # Git points these at the repo being committed; tests that use git themselves must not inherit them.
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX"):
        os.environ.pop(name, None)

    root = find_app_root(Path.cwd())
    if root is None:
        return 0
    tier = STAGES[stage]
    printer = report.Printer(sys.stderr, report.use_color(sys.stderr))
    printer.header(root.name, tier)
    result = run(root, tier=tier, if_changed=True, on_suite=printer.suite, on_check=printer.check)
    printer.summary(result)
    if result.ok:
        return 0
    if load_app(root).settings.on_fail == "report":
        print(f"hotel: report mode, so the {stage.split('-')[1]} continues.", file=sys.stderr)
        return 0
    print(
        f"hotel: {stage.split('-')[1]} stopped. Fix the failures above, or bypass once with --no-verify.",
        file=sys.stderr,
    )
    return 1
