"""Running suites: start any service a suite needs, run its checks, collect results."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from . import base, state
from .config import HELPERS_DIR, App, Check, ConfigError, Service, Suite, load_app

TAIL_LINES = 40
GUARD_DIR = Path(__file__).resolve().parent / "guard"  # holds the module every check's Python loads


@dataclass
class CheckResult:
    name: str
    ok: bool
    duration: float
    exit_code: int | None = None
    log: str | None = None  # path relative to the app root
    tail: str = ""
    note: str = ""
    before: str = ""  # for a failure: how the same check did before this change (see compare)
    new: bool | None = None  # True: this change broke it. False: it already failed. None: not known.


@dataclass
class SuiteResult:
    name: str
    tier: str
    source: str
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)


@dataclass
class RunResult:
    app: str
    tier: str
    suites: list[SuiteResult] = field(default_factory=list)
    duration: float = 0.0
    skipped: bool = False
    reason: str = ""
    since: base.Base | None = None   # what this change is compared with, if anything
    size: base.Size | None = None    # how big the change is since then

    @property
    def ok(self) -> bool:
        return all(suite.ok for suite in self.suites)

    @property
    def checks(self) -> list[CheckResult]:
        return [check for suite in self.suites for check in suite.checks]

    @property
    def failed(self) -> list[CheckResult]:
        return [check for check in self.checks if not check.ok]

    def to_dict(self) -> dict:
        return {
            "app": self.app,
            "tier": self.tier,
            "ok": self.ok,
            "skipped": self.skipped,
            "reason": self.reason,
            "duration": round(self.duration, 3),
            "change": None if self.size is None or self.since is None else {
                "since": self.since.name, "files": self.size.files,
                "added": self.size.added, "removed": self.size.removed, "large": self.size.large,
            },
            "suites": [
                {
                    "name": suite.name,
                    "tier": suite.tier,
                    "source": suite.source,
                    "ok": suite.ok,
                    "checks": [
                        {
                            "name": check.name,
                            "ok": check.ok,
                            "exit_code": check.exit_code,
                            "duration": round(check.duration, 3),
                            "note": check.note,
                            "before": check.before,
                            "new": check.new,
                            "log": check.log,
                            "tail": "" if check.ok else check.tail,
                        }
                        for check in suite.checks
                    ],
                }
                for suite in self.suites
            ],
        }


OnSuite = Callable[[Suite], None]
OnCheck = Callable[[Suite, CheckResult], None]


def select_suites(app: App, names: Sequence[str], tier: str) -> list[Suite]:
    """Named suites run whatever their tier. Otherwise `fast` runs the fast suites, `full` the
    fast and full ones, and `live` only the live ones: those never run unless asked for."""
    if names:
        by_name = {suite.name: suite for suite in app.suites}
        missing = [name for name in names if name not in by_name]
        if missing:
            listed = ", ".join(by_name) or "none"
            raise ConfigError(
                f"no suite named {', '.join(missing)} in this app's hotel.toml (it lists: {listed})."
            )
        return [by_name[name] for name in names]
    wanted = {"fast": ("fast",), "full": ("fast", "full"), "live": ("live",)}[tier]
    return [suite for suite in app.suites if suite.tier in wanted]


def run(  # noqa: PLR0913
    root: Path,
    names: Sequence[str] = (),
    tier: str = "fast",
    if_changed: bool = False,
    fail_fast: bool = False,
    on_suite: OnSuite | None = None,
    on_check: OnCheck | None = None,
) -> RunResult:
    """Load the app at `root` and run its suites. This is the entry point every adapter uses."""
    app = load_app(root)
    suites = select_suites(app, names, tier)
    whole_tier = not names
    stamp = state.fingerprint(root) if whole_tier else None

    if if_changed and stamp and state.load(root).get("passed", {}).get(tier) == stamp:
        return RunResult(
            app=root.name, tier=tier, skipped=True,
            reason="nothing changed since the last passing run",
        )

    result = execute(app, suites, tier, fail_fast, on_suite, on_check)
    result.since = base.find(root)
    if result.since is not None:
        result.size = base.size(root, result.since)
        if not result.ok:
            compare(app, suites, result, tier)

    if whole_tier:
        saved = state.load(root)
        passed = saved.setdefault("passed", {})
        if result.ok:
            passed[tier] = stamp
            if tier == "full":
                passed["fast"] = stamp
        else:
            passed.pop(tier, None)
        state.save(root, saved)
    state.write_last_run(root, result.to_dict())
    return result


def execute(  # noqa: PLR0913
    app: App,
    suites: Sequence[Suite],
    tier: str,
    fail_fast: bool = False,
    on_suite: OnSuite | None = None,
    on_check: OnCheck | None = None,
) -> RunResult:
    began = time.monotonic()
    logs = state.logs_dir(app.root)
    result = RunResult(app=app.root.name, tier=tier)
    stop = False

    for suite in suites:
        if stop:
            break
        if on_suite:
            on_suite(suite)
        outcome = SuiteResult(name=suite.name, tier=suite.tier, source=suite.source)
        result.suites.append(outcome)

        def record(check_result: CheckResult, suite: Suite = suite, outcome: SuiteResult = outcome) -> None:
            outcome.checks.append(check_result)
            if on_check:
                on_check(suite, check_result)

        subs = _placeholders(app.root, suite)
        env = _environment(app, suite, tier)
        service_proc = None
        try:
            if suite.service:
                service_proc, started = _start_service(suite, subs, env, app.root, logs)
                record(started)
                if not started.ok:
                    stop = fail_fast
                    continue
            for check in suite.checks:
                check_result = _run_check(suite, check, subs, env, app.root, logs)
                record(check_result)
                if not check_result.ok and fail_fast:
                    stop = True
                    break
        finally:
            if service_proc is not None:
                _kill_group(service_proc)

    result.duration = time.monotonic() - began
    return result


def compare(app: App, suites: Sequence[Suite], result: RunResult, tier: str) -> None:
    """For each failed check, say whether it was already failing before this change.

    The check as it was at the base commit is run on the app as it was at that commit, in a
    temporary copy. A check that passes there was broken by this change. One that fails there
    was failing already, and the two outputs are compared so that "already failing" is not
    said of a check that now fails for a different reason. A result at a commit is remembered,
    so the copy is only made when a failed check has not been run at this commit before.
    """
    since = result.since
    assert since is not None
    services = {suite.name for suite in suites if suite.service}
    failed = [
        (outcome.name, check) for outcome in result.suites for check in outcome.checks
        if not check.ok and check.name != "service"
    ]
    known = base.remembered(app.root, since)
    missing = [(s, c) for s, c in failed if f"{s}/{c.name}" not in known and s not in services]
    if missing:
        with base.checkout(app.root, since) as copy:
            for suite_name, check in missing:
                found = _run_before(copy, suite_name, check.name, tier, app.root)
                if isinstance(found, str):
                    check.before = found
                else:
                    known[f"{suite_name}/{check.name}"] = found
        base.remember(app.root, since, known)
    for suite_name, check in failed:
        was = known.get(f"{suite_name}/{check.name}")
        if suite_name in services:
            check.before = "not compared: this suite starts a service"
        elif was is None:
            continue  # _run_before already said why there is nothing to compare with
        elif was["ok"]:
            check.before, check.new = f"new: it passes on {since.name}", True
        elif was["tail"] == _comparable(check.tail, app.root):
            check.before, check.new = f"was already failing on {since.name}, with the same output", False
        else:
            check.before = (
                f"also fails on {since.name}, but with different output: compare "
                f"{check.log} with {was['log']}"
            )


def _run_before(copy: Path | None, suite_name: str, check_name: str, tier: str, root: Path) -> dict | str:
    """Run one check in the copy of the app at the base commit. Returns what to remember,
    or a sentence saying why it could not be compared."""
    if copy is None:
        return "not compared: the earlier version of the app could not be checked out"
    try:
        before = load_app(copy)
    except ConfigError:
        return "not compared: the app had no usable hotel.toml before this change"
    suite = next((s for s in before.suites if s.name == suite_name), None)
    check = next((c for c in suite.checks if c.name == check_name), None) if suite else None
    if suite is None or check is None:
        return "new check: it did not exist before this change"
    logs = state.logs_dir(root) / "before"
    logs.mkdir(exist_ok=True)
    was = _run_check(suite, check, _placeholders(copy, suite), _environment(before, suite, tier), copy, logs)
    log = os.path.relpath(logs / f"{_slug(suite.name)}__{_slug(check.name)}.log", root)
    return {"ok": was.ok, "tail": _comparable(_tail(root / log), copy), "log": log}


def _comparable(tail: str, root: Path) -> str:
    """A check's last lines with what differs from run to run taken out: the folder it ran
    in, and how long things took."""
    for folder in sorted({str(root), str(root.resolve())}, key=len, reverse=True):  # /private/var before /var
        tail = tail.replace(folder, ".")
    return re.sub(r"\b\d+(\.\d+)?\s?(ms|s|sec|seconds?)\b", "N s", tail)


def app_python(root: Path) -> str:
    """The command for the app's own Python, so its installed packages (pytest etc.) are found."""
    for candidate in (root / ".venv" / "bin" / "python", root / "venv" / "bin" / "python"):
        if candidate.is_file():
            return shlex.quote(str(candidate))
    if (root / "uv.lock").is_file() and shutil.which("uv"):
        return "uv run python"
    return "python3" if shutil.which("python3") else shlex.quote(sys.executable)


def _placeholders(root: Path, suite: Suite) -> dict[str, str]:
    return {
        "{app}": shlex.quote(str(root)),
        "{suite_dir}": shlex.quote(str(suite.dir or root)),
        "{helpers_dir}": shlex.quote(str((suite.dir or root) / HELPERS_DIR)),
        "{python}": shlex.quote(sys.executable),
        "{app_python}": app_python(root),
    }


def _expand(command: str, subs: dict[str, str]) -> str:
    for key, value in subs.items():
        command = command.replace(key, value)
    return command


def _environment(app: App, suite: Suite, tier: str) -> dict[str, str]:
    root = app.root
    env = dict(os.environ)
    env.update(
        HOTEL="1",
        HOTEL_APP_ROOT=str(root),
        HOTEL_SUITE=suite.name,
        HOTEL_SUITE_DIR=str(suite.dir or root),
        HOTEL_HELPERS_DIR=str((suite.dir or root) / HELPERS_DIR),
        HOTEL_TIER=tier,
    )
    env.pop("HOTEL_LIVE_PORTS", None)
    guarded = guarded_ports(app, suite)
    if guarded:
        env["HOTEL_LIVE_PORTS"] = ",".join(str(port) for port in guarded)
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(GUARD_DIR), env.get("PYTHONPATH")]))
    env.update(suite.env)
    return env


def guarded_ports(app: App, suite: Suite) -> list[int]:
    """The live ports this suite's tests may not connect to: all the app lists, except the
    port of a service the suite itself starts and tests. A live-tier suite is there to use
    the real thing, so nothing is kept from it."""
    if suite.tier == "live":
        return []
    own = None
    if suite.service is not None:
        own = suite.service.ready_port or urllib.parse.urlsplit(suite.service.ready_url or "").port
    return [port for port in app.settings.live_ports if port != own]


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "unnamed"


def _run_check(  # noqa: PLR0913
    suite: Suite, check: Check, subs: dict[str, str], env: dict[str, str], root: Path, logs: Path
) -> CheckResult:
    log_path = logs / f"{_slug(suite.name)}__{_slug(check.name)}.log"
    reached_path = log_path.with_suffix(".reached")  # where the guard writes each live port a test reached for
    reached_path.unlink(missing_ok=True)
    began = time.monotonic()
    test_dir = str(check.dir or suite.dir or root)
    subs = {**subs, "{test_dir}": shlex.quote(test_dir)}
    env = {**env, "HOTEL_TEST_DIR": test_dir, "HOTEL_GUARD_LOG": str(reached_path), **check.env}
    codes: list[int | None] = []  # each run's exit code; None for a run that ran out of time
    with log_path.open("wb") as log:
        for turn in range(1, check.times + 1):
            if check.times > 1:
                log.write(f"--- run {turn} of {check.times} ---\n".encode())
                log.flush()
            codes.append(_run_once(_expand(check.run, subs), root, env, log, check.timeout))
    failed = [code for code in codes if code not in check.ok_exit_codes]
    passed, timed_out = len(codes) - len(failed), None in codes
    code = failed[-1] if failed else codes[-1]   # what is shown: the last run that failed, if any did
    notes = [f"timed out after {check.timeout:g}s"] if timed_out else []
    if check.times > 1:
        notes.append(f"{passed} of {check.times} runs passed" + (f", {check.need} needed" if check.need < check.times else ""))
    note = "; ".join(notes)
    reached = _reached(reached_path)
    if reached:
        note = "; ".join(filter(None, [note, "a test reached for a live service: " + ", ".join(reached)]))
        with log_path.open("a") as log:
            log.write(
                "\nhotel: a test reached for a live service, which hotel.toml's live_ports forbids. "
                "Point it at a stand-in.\n" + "".join(f"  {line}\n" for line in reached)
            )
    ok = passed >= check.need and not reached
    return CheckResult(
        name=check.name,
        ok=ok,
        duration=time.monotonic() - began,
        exit_code=code,
        log=os.path.relpath(log_path, root),
        tail="" if ok else _tail(log_path),
        note=note,
    )


def _run_once(command: str, root: Path, env: dict[str, str], log, timeout: float) -> int | None:
    """Run a check's command once. Returns its exit code, or None if it ran out of time."""
    proc = subprocess.Popen(
        command, shell=True, cwd=root, env=env,
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        return proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    finally:
        if proc.poll() is None:
            _kill_group(proc)


def _reached(path: Path) -> list[str]:
    """What the guard wrote during a check: each "port 8001 from chat.py:88", once."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    path.unlink(missing_ok=True)
    return list(dict.fromkeys(line for line in lines if line))


def _start_service(
    suite: Suite, subs: dict[str, str], env: dict[str, str], root: Path, logs: Path
) -> tuple[subprocess.Popen | None, CheckResult]:
    service = suite.service
    assert service is not None
    began = time.monotonic()
    if _is_ready(service):
        return None, CheckResult("service", True, 0.0, note="already running, reused")

    log_path = logs / f"{_slug(suite.name)}__service.log"
    rel_log = os.path.relpath(log_path, root)
    with log_path.open("wb") as log:
        proc = subprocess.Popen(
            _expand(service.start, subs), shell=True, cwd=root, env={**env, **service.env},
            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=True,
        )

    def failed(note: str) -> tuple[None, CheckResult]:
        _kill_group(proc)
        return None, CheckResult(
            "service", False, time.monotonic() - began, exit_code=proc.returncode,
            log=rel_log, tail=_tail(log_path), note=note,
        )

    while time.monotonic() - began < service.ready_timeout:
        if _is_ready(service):
            return proc, CheckResult(
                "service", True, time.monotonic() - began, log=rel_log, note="started"
            )
        if proc.poll() is not None:
            return failed("exited before it became ready; the suite's checks were not run")
        time.sleep(0.2)
    return failed(
        f"not ready after {service.ready_timeout:g}s; the suite's checks were not run"
    )


_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_ready(service: Service) -> bool:
    if service.ready_url:
        try:
            with _NO_PROXY.open(service.ready_url, timeout=2):
                return True
        except urllib.error.HTTPError:
            return True  # the server answered, which is all "ready" means
        except (OSError, ValueError):
            return False
    try:
        with socket.create_connection(("127.0.0.1", service.ready_port), timeout=1):
            return True
    except OSError:
        return False


def _kill_group(proc: subprocess.Popen) -> None:
    """Stop a process and everything it started (it leads its own process group)."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        try:
            proc.wait(timeout=5)
            break
        except subprocess.TimeoutExpired:
            continue
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _tail(path: Path, lines: int = TAIL_LINES) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 32_000))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(text.rstrip().splitlines()[-lines:])
