"""AGENTS.md adapter: written instructions for AI agents that have no hook mechanism.

AGENTS.md is the instruction file most AI coding agents read at the start of a session.
A hook enforces the rule; this asks for it. Pair it with the git adapter for enforcement.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..config import load_app

START, END = "<!-- hotel:start -->", "<!-- hotel:end -->"


def _block(on_fail: str) -> str:
    if on_fail == "block":
        failing = (
            "If it fails, read the output (full logs are in `.hotel/logs/`), fix the cause in "
            "the code, and run it again. Do not weaken or delete checks to get a pass, and do "
            "not report the work as finished while it fails."
        )
    else:
        failing = (
            "If it fails, read the output (full logs are in `.hotel/logs/`) and either fix the "
            "cause or state clearly in your final message which checks are failing and why."
        )
    return f"""{START}
## Testing with hotel

This project uses `hotel` to run its test suites. `hotel.toml` lists them.

- Every time you finish a set of edits, run `hotel test`. It runs the fast suites and exits non-zero if any check fails.
- {failing}
- Before a commit or pull request, and after changes that affect how the app behaves end to end, run `hotel test --full`.
- `hotel list` shows the suites and their tests, `hotel test NAME` runs one suite, and `--json` gives machine-readable results.

### Changing tests

Tests live in `suites/` folders and are changed only through hotel's commands. Do not create, change, move or delete files under `suites/` by hand.

- Add a test: `hotel add NAME --suite SUITE --run "COMMAND" --description "what it proves" --why "reason for adding it"`. Add `--file PATH` for each file the test needs (use `{{test_dir}}` in the command to refer to them), and `--shared` if the test is general enough to be useful to any app.
- Change a test: `hotel edit NAME --suite SUITE --why "reason"` with only what changes: `--run`, `--description`, `--timeout`, `--file PATH` (adds or replaces that file) or `--remove-file NAME`. Everything else is kept. The old version is kept as `NAME_old`.
- Files that several tests in a suite share go in the suite's helpers folder, not copied into each test: `hotel helpers --suite SUITE --file PATH --why "reason"` (or `--remove-file NAME`). A test's command finds them at `{{helpers_dir}}`.
- There is no command to remove a test. If one should go, tell the user and leave it in place.
- Every add, edit and helpers change is recorded in `suites/changes.txt`. Say in your final message which tests and helpers you added or changed.
{END}"""


def install(root: Path, filename: str = "AGENTS.md") -> str:
    path = root / filename
    block = _block(load_app(root).settings.on_fail)
    if not path.exists():
        path.write_text(block + "\n")
        return f"agents: created {filename} with the hotel instructions"
    text = path.read_text()
    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.DOTALL)
    if pattern.search(text):
        path.write_text(pattern.sub(lambda _: block, text, count=1))
        return f"agents: updated the hotel section in {filename}"
    path.write_text(text.rstrip("\n") + "\n\n" + block + "\n")
    return f"agents: added a hotel section to {filename}"
