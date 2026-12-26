"""Loading an app's hotel.toml manifest and the suites it names."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

MANIFEST = "hotel.toml"
SUITE_FILE = "suite.toml"
TEST_FILE = "test.toml"
HELPERS_DIR = "helpers"  # files every test in a suite can use; never a test itself
LOCAL_SUITES_DIR = "suites"
PACKAGED_SUITES_DIR = "_suites"
# fast: every time edits are finished. full: also the slow end-to-end suites.
# live: suites that need the real thing (a real model, a real service). Only run when asked for.
TIERS = ("fast", "full", "live")
ON_FAIL = ("block", "report")
MAX_PORT = 65535


class ConfigError(Exception):
    """The manifest or a suite definition is missing or invalid."""


@dataclass
class Check:
    name: str
    run: str
    timeout: float = 600.0
    ok_exit_codes: tuple[int, ...] = (0,)
    env: dict[str, str] = field(default_factory=dict)
    description: str = ""
    dir: Path | None = None  # set for a test that has its own folder inside the suite
    times: int = 1  # how many times the command is run
    need: int = 1   # how many of those runs must pass (for a test whose answer can vary, like a model's)


@dataclass
class Service:
    """A long-running process (usually the app itself) a suite needs while it runs."""

    start: str
    ready_url: str | None = None
    ready_port: int | None = None
    ready_timeout: float = 60.0
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class Suite:
    name: str
    tier: str
    source: str  # "inline", "app" or "builtin"
    checks: list[Check]
    description: str = ""
    dir: Path | None = None
    service: Service | None = None
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class Settings:
    on_fail: str = "block"
    max_attempts: int = 3
    live_ports: tuple[int, ...] = ()  # the app's real running services: tests may not connect to them


@dataclass
class App:
    root: Path
    settings: Settings
    suites: list[Suite]


def find_app_root(start: Path) -> Path | None:
    """Walk up from `start` to the nearest folder containing hotel.toml."""
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / MANIFEST).is_file():
            return folder
    return None


def builtin_suite_dirs() -> list[Path]:
    """Folders searched for shared suites, most specific first."""
    dirs = [Path(p) for p in os.environ.get("HOTEL_SUITES_PATH", "").split(os.pathsep) if p]
    here = Path(__file__).resolve().parent
    dirs.append(here / PACKAGED_SUITES_DIR)  # installed as a copy
    dirs.append(here.parents[1] / LOCAL_SUITES_DIR)  # linked to the hotel repo
    return [d for d in dirs if d.is_dir()]


def is_old_name(name: str) -> bool:
    """True for the kept previous version of a replaced test: `name_old`, `name_old2`, ..."""
    return re.search(r"_old\d*$", name) is not None


def load_tests(suite_dir: Path) -> list[Check]:
    """The tests kept as folders inside a suite: one `<test>/test.toml` each, in name order.

    Folders ending in `_old` are previous versions kept by `hotel edit`; they never run.
    Neither does the `helpers` folder, which holds files the tests share.
    """
    tests = []
    for child in sorted(suite_dir.iterdir()):
        path = child / TEST_FILE
        if is_old_name(child.name) or child.name == HELPERS_DIR or not path.is_file():
            continue
        raw = _read_toml(path)
        check = _parse_check({**raw, "name": child.name}, str(path))
        check.description = str(raw.get("description", ""))
        check.dir = child
        tests.append(check)
    return tests


def builtin_suites() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for base in builtin_suite_dirs():
        for child in sorted(base.iterdir()):
            if (child / SUITE_FILE).is_file():
                found.setdefault(child.name, child)
    return found


def read_suite_description(suite_dir: Path) -> str:
    try:
        return str(_read_toml(suite_dir / SUITE_FILE).get("description", ""))
    except ConfigError:
        return ""


def load_app(root: Path) -> App:
    path = root / MANIFEST
    if not path.is_file():
        raise ConfigError(f"no {MANIFEST} in {root}. Run `hotel init` to create one.")
    raw = _read_toml(path)

    settings = _parse_settings(raw.get("hotel", {}))
    entries = raw.get("suite", [])
    if not isinstance(entries, list):
        raise ConfigError(f"{MANIFEST}: suites must be written as [[suite]] blocks.")

    builtins = builtin_suites()
    suites: list[Suite] = []
    seen: set[str] = set()
    for entry in entries:
        suite = _resolve_suite(entry, root, builtins)
        if suite.name in seen:
            raise ConfigError(f"{MANIFEST}: suite '{suite.name}' is listed twice.")
        seen.add(suite.name)
        suites.append(suite)
    return App(root=root, settings=settings, suites=suites)


def _read_toml(path: Path) -> dict:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path} is not valid TOML: {error}") from error


def _parse_settings(raw: object) -> Settings:
    if not isinstance(raw, dict):
        raise ConfigError(f"{MANIFEST}: [hotel] must be a table.")
    settings = Settings()
    if "on_fail" in raw:
        if raw["on_fail"] not in ON_FAIL:
            raise ConfigError(f"{MANIFEST}: on_fail must be one of {', '.join(ON_FAIL)}.")
        settings.on_fail = raw["on_fail"]
    if "max_attempts" in raw:
        if not isinstance(raw["max_attempts"], int) or raw["max_attempts"] < 0:
            raise ConfigError(f"{MANIFEST}: max_attempts must be a whole number, 0 or more.")
        settings.max_attempts = raw["max_attempts"]
    if "live_ports" in raw:
        ports = raw["live_ports"]
        if not isinstance(ports, list) or not all(_is_port(port) for port in ports):
            raise ConfigError(f"{MANIFEST}: live_ports must be a list of port numbers, like [8000, 8001].")
        settings.live_ports = tuple(ports)
    return settings


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_port(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_PORT


_ENTRY_KEYS = {"name", "use", "tier", "env", "service", "check", "description"}


def _resolve_suite(entry: object, root: Path, builtins: dict[str, Path]) -> Suite:
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
        raise ConfigError(f"{MANIFEST}: every [[suite]] needs a name.")
    name = entry["name"]
    where = f"{MANIFEST}: suite '{name}'"
    unknown = set(entry) - _ENTRY_KEYS
    if unknown:
        raise ConfigError(f"{where} has unknown setting(s): {', '.join(sorted(unknown))}.")

    if "check" in entry:
        if "use" in entry:
            raise ConfigError(f"{where} has both its own checks and `use`; pick one.")
        base: dict = {}
        source, suite_dir = "inline", None
        raw_checks = entry["check"]
    else:
        ref = entry.get("use", name)
        local = root / LOCAL_SUITES_DIR / ref
        if (local / SUITE_FILE).is_file():
            source, suite_dir = "app", local
        elif ref in builtins:
            source, suite_dir = "builtin", builtins[ref]
        else:
            shared = ", ".join(sorted(builtins)) or "none"
            raise ConfigError(
                f"{where}: no suite named '{ref}'. Looked in {local} and the shared suites "
                f"({shared}). Create it with `hotel new {ref}` or give the suite its own "
                f"[[suite.check]] entries."
            )
        base = _read_toml(suite_dir / SUITE_FILE)
        where = f"{suite_dir / SUITE_FILE}"
        raw_checks = base.get("check", [])

    tier = entry.get("tier", base.get("tier", "fast"))
    if tier not in TIERS:
        raise ConfigError(f"{MANIFEST}: suite '{name}' tier must be one of {', '.join(TIERS)}.")

    if not isinstance(raw_checks, list):
        raise ConfigError(f"{where}: checks must be written as [[check]] blocks.")
    checks = [_parse_check(raw, where) for raw in raw_checks]
    if suite_dir is not None:
        checks += load_tests(suite_dir)
    if not checks:
        raise ConfigError(
            f"{where} has no tests. Add one with `hotel add`, or write a [[check]] with name and run."
        )
    names = [check.name for check in checks]
    repeated = sorted({n for n in names if names.count(n) > 1})
    if repeated:
        raise ConfigError(f"{where}: more than one test is named {', '.join(repeated)}.")

    raw_service = entry.get("service", base.get("service"))
    env = {**_str_table(base.get("env", {}), where), **_str_table(entry.get("env", {}), where)}
    return Suite(
        name=name,
        tier=tier,
        source=source,
        checks=checks,
        description=str(entry.get("description", base.get("description", ""))),
        dir=suite_dir,
        service=_parse_service(raw_service, where) if raw_service is not None else None,
        env=env,
    )


def _parse_check(raw: object, where: str) -> Check:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not isinstance(raw.get("run"), str):
        raise ConfigError(f"{where}: every check needs a `name` and a `run` command.")
    codes = raw.get("ok_exit_codes", [0])
    if not isinstance(codes, list) or not all(isinstance(c, int) for c in codes):
        raise ConfigError(f"{where}: check '{raw['name']}' ok_exit_codes must be a list of numbers.")
    times = raw.get("times", 1)
    need = raw.get("need", times)
    if not _is_count(times) or not _is_count(need) or need > times:
        raise ConfigError(
            f"{where}: check '{raw['name']}' needs `times` to be a whole number, 1 or more, and "
            f"`need` to be from 1 to `times`."
        )
    return Check(
        name=raw["name"],
        run=raw["run"],
        times=times,
        need=need,
        timeout=_number(raw.get("timeout", 600), f"{where}: check '{raw['name']}' timeout"),
        ok_exit_codes=tuple(codes),
        env=_str_table(raw.get("env", {}), where),
    )


def _parse_service(raw: object, where: str) -> Service:
    if not isinstance(raw, dict) or not isinstance(raw.get("start"), str):
        raise ConfigError(f"{where}: a service needs a `start` command.")
    url, port = raw.get("ready_url"), raw.get("ready_port")
    if url is None and port is None:
        raise ConfigError(
            f"{where}: a service needs `ready_url` or `ready_port` so hotel knows when it is up."
        )
    if port is not None and not isinstance(port, int):
        raise ConfigError(f"{where}: service ready_port must be a number.")
    return Service(
        start=raw["start"],
        ready_url=str(url) if url is not None else None,
        ready_port=port,
        ready_timeout=_number(raw.get("ready_timeout", 60), f"{where}: service ready_timeout"),
        env=_str_table(raw.get("env", {}), where),
    )


def _number(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigError(f"{what} must be a positive number of seconds.")
    return float(value)


def _str_table(raw: object, where: str) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: env must be a table of NAME = \"value\" pairs.")
    return {str(key): str(value) for key, value in raw.items()}
