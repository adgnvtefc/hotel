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
SERVICE = "service"  # the name of the result that says how a suite's service started: not a check of the app
REUSED = "already running, reused"  # the service was not started by hotel: it may not be this folder's code
# A command that replaces or drops PYTHONPATH, which is how the guard gets into each Python.
# `PYTHONPATH=lib:$PYTHONPATH` adds to it, and is fine.
SETS_ITS_OWN_PATH = re.compile(
    r"\bPYTHONPATH=(?![^\s;&|]*\$\{?PYTHONPATH)|\bunset\s+(-v\s+)?PYTHONPATH\b|-u\s*PYTHONPATH\b|\benv\s+(-\S+\s+)*-i\b"
)
DROPS_THE_GUARD = (
    "not run: the command sets or clears PYTHONPATH itself, which switches off the live_ports guard. "
    "Set it in `env` instead, or add to it (PYTHONPATH=lib:$PYTHONPATH)"
)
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
    output: str = ""  # a fingerprint of everything the check printed, to tell "the same failure" by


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

    code = base.tree(root)  # before anything runs: the id of the code the checks are about to see
    result = execute(app, suites, tier, fail_fast, on_suite, on_check)
    if code is not None and base.tree(root) == code:  # a file changed while the checks ran: which code they saw is not known
        base.record(root, code, {
            base.key(root, outcome.name, check.name): {"ok": check.ok, "output": check.output}
            for outcome in result.suites if not _reused(outcome)
            for check in outcome.checks if check.name != SERVICE
        })
    result.since = base.find(root)
    if result.since is not None:
        result.size = base.size(root, result.since)
        if not result.ok:
            compare(root, result)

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
        env = _environment(app.root, suite, tier)
        ports = guarded_ports(app, suite)
        service_reached = logs / f"{_slug(suite.name)}__service.reached"
        service_reached.unlink(missing_ok=True)
        service_proc = None
        try:
            if suite.service:
                refused = None
                if service_port(suite) in ports:
                    refused = (
                        f"port {service_port(suite)} is one of this app's live ports, so these tests could "
                        "reach the real, running app. They were not run: give the suite's copy a port of its own"
                    )
                elif ports and SETS_ITS_OWN_PATH.search(suite.service.start):
                    refused = DROPS_THE_GUARD
                if refused:
                    record(CheckResult(SERVICE, False, 0.0, note=refused))
                    stop = fail_fast
                    continue
                service_env = _guard({**env, **suite.service.env}, ports, service_reached)
                service_proc, started = _start_service(suite, subs, service_env, app.root, logs)
                record(started)
                if not started.ok:
                    stop = fail_fast
                    continue
            for check in suite.checks:
                check_result = _run_check(suite, check, subs, env, app.root, logs, ports)
                record(check_result)
                if not check_result.ok and fail_fast:
                    stop = True
                    break
        finally:
            if service_proc is not None:
                _kill_group(service_proc)
        reached = _reached(service_reached)
        if reached:  # the app the suite started tried to use a real service while it was being tested
            record(CheckResult(SERVICE, False, 0.0, note="it reached for a live service: " + ", ".join(reached)))

    result.duration = time.monotonic() - began
    return result


def _reused(outcome: SuiteResult) -> bool:
    """Whether the suite's checks ran against a service hotel did not start."""
    return any(check.name == SERVICE and check.note == REUSED for check in outcome.checks)


def compare(root: Path, result: RunResult) -> None:
    """For each failed check, say whether it was already failing before this change.

    Nothing is run. Every run files its results under git's id for the code it ran on
    (base.record), so this looks up what hotel found when it ran on the code exactly as it
    was at the commit this change started from. If hotel never ran on that code, the answer
    is "not known", never a guess.
    """
    since = result.since
    assert since is not None
    earlier = base.recorded(root, base.tree_of(root, since))
    for outcome in result.suites:
        for check in outcome.checks:
            if check.ok or check.name == SERVICE:
                continue
            was = earlier.get(base.key(root, outcome.name, check.name) or "")
            if _reused(outcome):
                check.before = "not known: the suite's service was already running, so this run did not test this folder's code"
            elif was is None:
                check.before = f"not known: hotel has no result for the code this change started from ({since.said})"
            elif was["ok"]:
                check.before, check.new = f"new: it passed on {since.name} ({earlier['at']})", True
            elif was["output"] == check.output:
                check.before, check.new = f"was already failing on {since.name}, with the same output ({earlier['at']})", False
            else:
                check.before = f"was already failing on {since.name}, but its output has changed since ({earlier['at']})"


def _fingerprint(log_path: Path, root: Path) -> str:
    """A fingerprint of everything a check printed, with what differs from run to run taken
    out first: the folder it ran in, and how long things took."""
    try:
        text = log_path.read_text(errors="replace")
    except OSError:
        return ""
    for folder in sorted({str(root), str(root.resolve())}, key=len, reverse=True):  # /private/var before /var
        text = text.replace(folder, ".")
    return base.digest(re.sub(r"\b\d+(\.\d+)?\s?(ms|s|sec|seconds?)\b", "N s", text))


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


def _environment(root: Path, suite: Suite, tier: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        HOTEL="1",
        HOTEL_APP_ROOT=str(root),
        HOTEL_SUITE=suite.name,
        HOTEL_SUITE_DIR=str(suite.dir or root),
        HOTEL_HELPERS_DIR=str((suite.dir or root) / HELPERS_DIR),
        HOTEL_TIER=tier,
    )
    env.update(suite.env)
    return env


def service_port(suite: Suite) -> int | None:
    """The port of the service a suite starts, if it says one."""
    if suite.service is None:
        return None
    try:
        return suite.service.ready_port or urllib.parse.urlsplit(suite.service.ready_url or "").port
    except ValueError:  # a ready_url with a port that is not a port: the service check will say so
        return None


def guarded_ports(app: App, suite: Suite) -> list[int]:
    """The live ports this suite's tests may not connect to: all the app lists. A suite that
    starts its own copy of the app starts it on some other port. A live-tier suite is there
    to use the real thing, so the app's list is not kept from it.

    Ports a hotel run further out already forbids stay forbidden: a check that itself runs
    `hotel test` on another folder does not get around its own app's list that way."""
    outer = {int(port) for port in os.environ.get("HOTEL_LIVE_PORTS", "").split(",") if port.isdigit()}
    return sorted(outer if suite.tier == "live" else outer | set(app.settings.live_ports))


def _guard(env: dict[str, str], ports: list[int], reached: Path) -> dict[str, str]:
    """`env` with the guard switched on for these ports. Always applied last, so nothing a
    suite or a check sets in its own `env` can switch it off."""
    if not ports:
        return env
    return {
        **env,
        "HOTEL_LIVE_PORTS": ",".join(str(port) for port in ports),
        # a run inside a run: the outer one is told too, even if the inner failure is swallowed
        "HOTEL_GUARD_LOG": os.pathsep.join(filter(None, [str(reached), os.environ.get("HOTEL_GUARD_LOG")])),
        "PYTHONPATH": os.pathsep.join(filter(None, [str(GUARD_DIR), env.get("PYTHONPATH")])),
    }


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "unnamed"


def _run_check(  # noqa: PLR0913
    suite: Suite, check: Check, subs: dict[str, str], env: dict[str, str], root: Path, logs: Path,
    ports: Sequence[int] = (),
) -> CheckResult:
    log_path = logs / f"{_slug(suite.name)}__{_slug(check.name)}.log"
    reached_path = log_path.with_suffix(".reached")  # where the guard writes each live port a test reached for
    reached_path.unlink(missing_ok=True)
    began = time.monotonic()
    test_dir = str(check.dir or suite.dir or root)
    subs = {**subs, "{test_dir}": shlex.quote(test_dir)}
    env = _guard({**env, "HOTEL_TEST_DIR": test_dir, **check.env}, list(ports), reached_path)
    command = _expand(check.run, subs)
    if ports and SETS_ITS_OWN_PATH.search(command):
        log_path.write_text(f"hotel: {DROPS_THE_GUARD}.\n")
        return CheckResult(check.name, False, 0.0, log=os.path.relpath(log_path, root), tail=_tail(log_path), note=DROPS_THE_GUARD)
    codes: list[int | None] = []  # each run's exit code; None for a run that ran out of time
    starts: list[int] = []        # where each run's output begins in the log,
    ends: list[int] = []          # and where it ends
    with log_path.open("wb") as log:
        for turn in range(1, check.times + 1):
            if check.times > 1:
                log.write(f"--- run {turn} of {check.times} ---\n".encode())
                log.flush()
            starts.append(log.tell())
            codes.append(_run_once(command, root, env, log, check.timeout))
            ends.append(log.tell())
    failed = [turn for turn, code in enumerate(codes) if code not in check.ok_exit_codes]
    passed, timed_out = len(codes) - len(failed), None in codes
    code = codes[failed[-1]] if failed else codes[-1]   # what is shown: the last run that failed, if any did
    shown = (starts[failed[-1]], ends[failed[-1]]) if failed else (0, ends[-1])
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
        tail="" if ok else _tail(log_path, *(() if reached else shown)),
        note=note,
        output=_fingerprint(log_path, root),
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
        return None, CheckResult(SERVICE, True, 0.0, note=REUSED)

    log_path = logs / f"{_slug(suite.name)}__service.log"
    rel_log = os.path.relpath(log_path, root)
    with log_path.open("wb") as log:
        proc = subprocess.Popen(
            _expand(service.start, subs), shell=True, cwd=root, env=env,
            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=True,
        )

    def failed(note: str) -> tuple[None, CheckResult]:
        _kill_group(proc)
        return None, CheckResult(
            SERVICE, False, time.monotonic() - began, exit_code=proc.returncode,
            log=rel_log, tail=_tail(log_path), note=note,
        )

    while time.monotonic() - began < service.ready_timeout:
        if _is_ready(service):
            return proc, CheckResult(
                SERVICE, True, time.monotonic() - began, log=rel_log, note="started"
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


def _tail(path: Path, begin: int = 0, end: int | None = None, lines: int = TAIL_LINES) -> str:
    """The last lines of a log, or of the part of it between two places (one run of several)."""
    try:
        with path.open("rb") as handle:
            if end is None:
                end = handle.seek(0, os.SEEK_END)
            handle.seek(max(begin, end - 32_000))
            text = handle.read(end - handle.tell()).decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(text.rstrip().splitlines()[-lines:])
