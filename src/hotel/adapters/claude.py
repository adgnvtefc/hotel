"""Claude Code adapter: a Stop hook that runs the fast tier when Claude finishes a turn."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .. import report, state
from ..config import ConfigError, Settings, find_app_root, load_app
from ..runner import run

HOOK_COMMAND = "hotel hook claude"
HOOK_TIMEOUT_SECONDS = 600


def install(root: Path) -> str:
    path = root / ".claude" / "settings.json"
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except ValueError as error:
            raise ConfigError(f"{path} is not valid JSON ({error}); fix it and retry.") from error
        if not isinstance(data, dict):
            raise ConfigError(f"{path} does not contain a JSON object; fix it and retry.")
    hooks = data.setdefault("hooks", {})
    stop = hooks.setdefault("Stop", []) if isinstance(hooks, dict) else None
    if not isinstance(stop, list):
        raise ConfigError(f"{path} has an unexpected `hooks` shape; add the hook by hand.")

    for group in stop:
        for hook in group.get("hooks", []) if isinstance(group, dict) else []:
            if HOOK_COMMAND in str(hook.get("command", "")):
                return f"claude: already installed in {path.relative_to(root)}"

    stop.append(
        {"hooks": [{"type": "command", "command": HOOK_COMMAND, "timeout": HOOK_TIMEOUT_SECONDS}]}
    )
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")
    return (
        f"claude: added a Stop hook to {path.relative_to(root)}. "
        "Claude Code will run the fast tier each time it finishes a turn here."
    )


def hook(stdin_text: str) -> int:
    """Entry point Claude Code calls. Exit 2 sends Claude back to work; exit 0 lets it stop."""
    try:
        payload = json.loads(stdin_text) if stdin_text.strip() else {}
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    start = payload.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    root = find_app_root(Path(start))
    if root is None:
        return 0  # not a hotel app: stay out of the way

    session = str(payload.get("session_id") or "default")
    settings = Settings()
    try:
        settings = load_app(root).settings
        result = run(root, tier="fast", if_changed=True)
        ok, skipped = result.ok, result.skipped
        headline = "\n".join([report.summary_line(result), *report.closing_lines(result)])
        details = "" if ok else report.failures(result)
    except ConfigError as error:
        ok, skipped = False, False
        headline, details = "hotel is misconfigured", str(error)

    saved = state.load(root)
    attempts = saved.setdefault("attempts", {})

    if ok:
        if attempts.pop(session, None) is not None:
            state.save(root, saved)
        if not skipped:
            _tell_user(f"hotel: {headline}")
        return 0

    if settings.on_fail == "report":
        _tell_user(f"hotel: {headline} (report mode, not blocking)\n{details}")
        return 0

    attempt = int(attempts.get(session, 0)) + 1
    if attempt > settings.max_attempts:
        attempts.pop(session, None)
        state.save(root, saved)
        _tell_user(
            f"hotel: still failing after {settings.max_attempts} fix attempts, so Claude was "
            f"allowed to stop. Run `hotel test` to see what is failing.\n{details}"
        )
        return 0

    attempts[session] = attempt
    for stale in list(attempts)[:-50]:
        del attempts[stale]
    state.save(root, saved)
    sys.stderr.write(
        f"hotel: fix attempt {attempt} of {settings.max_attempts}. {headline}\n"
        "The work is not finished while these checks fail. Fix the cause in the code "
        "(do not weaken or delete the checks), then finish again. "
        "Re-run them yourself with `hotel test`.\n\n"
        f"{details}\n"
    )
    return 2


def _tell_user(message: str) -> None:
    print(json.dumps({"systemMessage": message}))
