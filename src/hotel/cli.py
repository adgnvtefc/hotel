"""The `hotel` command."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from . import __version__, changes, report
from .adapters import agents, claude, git
from .config import (
    LOCAL_SUITES_DIR, MANIFEST, SUITE_FILE, TIERS, ConfigError,
    builtin_suites, find_app_root, load_app, read_suite_description,
)
from .runner import run

EXIT_PASS, EXIT_FAIL, EXIT_USAGE = 0, 1, 2

MANIFEST_HEADER = """\
# hotel.toml lists the test suites this application runs.
#
#   hotel test          run the fast tier (what runs every time edits are finished)
#   hotel test --full   also run the slow end-to-end suites
#   hotel test --live   run only the suites that need the real thing (a real model, a real service)
#   hotel test NAME     run one suite
#   hotel list          show the suites and where each comes from
#   hotel add / edit    add a test, or change one (the old version is kept)
#   hotel helpers       add or change files every test in a suite can use

[hotel]
# What happens when a check fails in an automatic run (AI agent finishing, git commit):
#   "block"  = the agent is sent back to fix it / the commit is stopped
#   "report" = failures are shown, nothing is stopped
on_fail = "block"
# In "block" mode, how many times in a row an AI agent is sent back before it may stop anyway.
max_attempts = 3
# The ports of this app's real, running services on this machine. A test that connects to one
# fails its check: tests use stand-ins. Suites in the live tier are the exception.
# live_ports = [8000]
"""

MANIFEST_FOOTER = """
# A suite can be defined right here with its own commands:
#
# [[suite]]
# name = "unit"
# tier = "fast"
# [[suite.check]]
# name = "tests"
# run = "npm test"
#
# An end-to-end suite can start the app, wait until it answers, test it, then stop it:
#
# [[suite]]
# name = "smoke"
# use = "http-smoke"          # a shared suite that ships with hotel
# tier = "full"
# env = { HOTEL_SMOKE_URLS = "http://localhost:3000/" }
# [suite.service]
# start = "npm run dev"
# ready_url = "http://localhost:3000/"
"""

SUITE_TEMPLATE = """\
description = "Describe what this suite proves about the app."
tier = "{tier}"

# Each [[check]] is one command, run from the app's root folder. Exit code 0 means pass.
# Placeholders you can use in commands:
#   {{suite_dir}}   this folder (for scripts and test files kept next to this file)
#   {{helpers_dir}} this folder's helpers/, files all its tests share (`hotel helpers`)
#   {{app}}         the app's root folder
#   {{app_python}}  the app's own Python      {{python}}  hotel's Python
[[check]]
name = "example"
run = "echo replace this with a real check"

# For an end-to-end suite, hotel can start the app first and stop it afterwards:
# [service]
# start = "npm run dev"
# ready_url = "http://localhost:3000/"
# ready_timeout = 60
"""


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as error:
        print(f"hotel: {error}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("\nhotel: interrupted", file=sys.stderr)
        return 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hotel", description="Run an application's test suites."
    )
    parser.add_argument("--version", action="version", version=f"hotel {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def app_option(p: argparse.ArgumentParser) -> None:
        p.add_argument("--app", metavar="DIR", help="the app folder (default: found from the current folder)")

    test = sub.add_parser("test", help="run suites; exits 0 if everything passes, 1 if not")
    test.add_argument("suites", nargs="*", metavar="SUITE", help="run only these suites, whatever their tier")
    which = test.add_mutually_exclusive_group()
    which.add_argument("--full", action="store_true", help="run the fast and full tiers, not only the fast one")
    which.add_argument("--live", action="store_true",
                       help="run only the live tier: suites that need the real thing, such as a real model")
    test.add_argument("--json", action="store_true", help="print machine-readable results")
    test.add_argument("--if-changed", action="store_true", help="skip if nothing changed since the last passing run")
    test.add_argument("--fail-fast", action="store_true", help="stop at the first failing check")
    app_option(test)
    test.set_defaults(func=_cmd_test)

    listing = sub.add_parser("list", help="show this app's suites and the shared suites available")
    app_option(listing)
    listing.set_defaults(func=_cmd_list)

    init = sub.add_parser("init", help=f"create {MANIFEST} for the app in the current folder")
    init.add_argument("--force", action="store_true", help=f"overwrite an existing {MANIFEST}")
    init.set_defaults(func=_cmd_init)

    new = sub.add_parser("new", help="create a new suite inside this app's suites/ folder")
    new.add_argument("name")
    new.add_argument("--tier", choices=TIERS, default="fast")
    app_option(new)
    new.set_defaults(func=_cmd_new)

    def change_options(p: argparse.ArgumentParser, removes: bool) -> None:
        p.add_argument("--why", required=True, metavar="TEXT",
                       help="why this change is being made; written to the change record")
        p.add_argument("--file", action="append", default=[], metavar="PATH",
                       help="a file to copy in, replacing any file of the same name (repeatable)")
        if removes:
            p.add_argument("--remove-file", action="append", default=[], metavar="NAME",
                           help="a file to take out, by its name (repeatable)")
        app_option(p)

    def test_options(p: argparse.ArgumentParser, whole: bool) -> None:
        p.add_argument("name", metavar="TEST", help="the test's name")
        p.add_argument("--suite", required=True, help="the suite the test belongs to")
        p.add_argument("--run", required=whole, metavar="COMMAND",
                       help="the command that runs the test from the app's root folder; exit code 0 "
                            "means pass. {test_dir} is the test's own folder, {helpers_dir} the "
                            "suite's shared helpers, {app} the app's root")
        p.add_argument("--description", required=whole, metavar="TEXT", help="what the test proves, in one sentence")
        p.add_argument("--timeout", type=float, metavar="SECONDS", help="stop the test after this long (default 600)")
        p.add_argument("--times", type=int, metavar="N", help="run the command N times (default 1)")
        p.add_argument("--need", type=int, metavar="N",
                       help="how many of those runs must pass (default: all of them)")
        change_options(p, removes=not whole)

    add = sub.add_parser(
        "add", help="add a new test to a suite (there is no command that removes one)",
        description="Add a new test. It goes into this app's suites/ folder, or with --shared into "
                    "hotel's shared suites for tests that are useful to any app. Recorded in changes.txt.",
    )
    test_options(add, whole=True)
    add.add_argument("--shared", action="store_true", help="put the test in hotel's shared suites instead of this app")
    add.add_argument("--tier", choices=TIERS, default="fast", help="tier for the suite if it has to be created")
    add.set_defaults(func=_cmd_add, remove_file=[])

    edit = sub.add_parser(
        "edit", help="change a test, giving only what changes; the old version is kept as TEST_old",
        description="Change a test. Give --why and only what changes; the rest is kept. The current "
                    "version is kept beside it as TEST_old and no longer runs. Older kept copies "
                    "that git already holds are removed. Recorded in changes.txt.",
    )
    test_options(edit, whole=False)
    edit.set_defaults(func=_cmd_edit)

    helpers = sub.add_parser(
        "helpers", help="add or change files that every test in a suite can use",
        description="Add, replace or remove files in a suite's helpers/ folder. Tests find it at "
                    "{helpers_dir} in their command, or in $HOTEL_HELPERS_DIR. The previous version "
                    "is kept as helpers_old, as with `hotel edit`. Recorded in changes.txt.",
    )
    helpers.add_argument("--suite", required=True, help="the suite whose tests share these files")
    change_options(helpers, removes=True)
    helpers.set_defaults(func=_cmd_helpers)

    install = sub.add_parser(
        "install", help="make hotel run automatically: claude (Stop hook), git (commit/push hooks), agents (AGENTS.md)"
    )
    install.add_argument("targets", nargs="+", choices=("claude", "git", "agents"), metavar="TARGET")
    app_option(install)
    install.set_defaults(func=_cmd_install)

    hook = sub.add_parser("hook", help="entry point called by installed hooks (not for typing by hand)")
    hook.add_argument("adapter", choices=("claude", "git"))
    hook.add_argument("stage", nargs="?", default="pre-commit")
    hook.set_defaults(func=_cmd_hook)
    return parser


def _root(args: argparse.Namespace) -> Path:
    if getattr(args, "app", None):
        root = Path(args.app).resolve()
        if not (root / MANIFEST).is_file():
            raise ConfigError(f"no {MANIFEST} in {root}.")
        return root
    root = find_app_root(Path.cwd())
    if root is None:
        raise ConfigError(
            f"no {MANIFEST} found in this folder or any folder above it. "
            "Run `hotel init` in the app's root folder to create one."
        )
    return root


def _cmd_test(args: argparse.Namespace) -> int:
    root = _root(args)
    tier = "live" if args.live else "full" if args.full else "fast"
    common = dict(names=args.suites, tier=tier, if_changed=args.if_changed, fail_fast=args.fail_fast)
    if args.json:
        result = run(root, **common)
        print(json.dumps(result.to_dict(), indent=2))
    else:
        printer = report.Printer(sys.stdout, report.use_color(sys.stdout))
        printer.header(root.name, tier, args.suites)
        result = run(root, on_suite=printer.suite, on_check=printer.check, **common)
        printer.summary(result)
    return EXIT_PASS if result.ok else EXIT_FAIL


def _cmd_list(args: argparse.Namespace) -> int:
    root = Path(args.app).resolve() if args.app else find_app_root(Path.cwd())
    used: set[str] = set()
    if root is not None and (root / MANIFEST).is_file():
        app = load_app(root)
        print(f"Suites for {root.name} ({MANIFEST}):")
        if not app.suites:
            print("  (none yet)")
        for suite in app.suites:
            if suite.source == "builtin" and suite.dir:
                used.add(suite.dir.name)
            where = {"inline": "defined in hotel.toml", "app": "this app's suites/", "builtin": "shared"}[suite.source]
            count = f"{len(suite.checks)} test{'s' if len(suite.checks) != 1 else ''}"
            service = ", starts a service" if suite.service else ""
            print(f"  {suite.name:<20} {suite.tier:<5} {where}, {count}{service}")
            if suite.description:
                print(f"  {'':<20}       {suite.description}")
            for check in suite.checks:
                about = f"  {check.description}" if check.description else ""
                print(f"  {'':<20}       - {check.name}{about}")
        print()
    else:
        print(f"No {MANIFEST} here. Run `hotel init` to create one.\n")

    print("Shared suites that ship with hotel:")
    for name, folder in sorted(builtin_suites().items()):
        marker = " (in use)" if name in used else ""
        print(f"  {name:<20} {read_suite_description(folder)}{marker}")
    return EXIT_PASS


def _detect_suites(root: Path) -> list[tuple[str, str]]:
    """Pick shared suites that fit what is in the folder. Returns (suite, reason) pairs."""
    picks = []
    python_markers = [f for f in ("pyproject.toml", "requirements.txt", "setup.py") if (root / f).exists()]
    if python_markers or any(root.glob("*.py")):
        picks.append(("python-lint", "Python files found"))
        has_tests = (root / "tests").is_dir() or (root / "pytest.ini").exists()
        if not has_tests and (root / "pyproject.toml").exists():
            has_tests = "pytest" in (root / "pyproject.toml").read_text(errors="replace")
        if has_tests:
            picks.append(("python-tests", "pytest tests found"))
    if (root / "package.json").exists():
        picks.append(("js-lint", "package.json found"))
        picks.append(("node-scripts", "package.json found"))
    picks.append(("secrets", "every app"))
    return picks


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path.cwd()
    path = root / MANIFEST
    if path.exists() and not args.force:
        raise ConfigError(f"{MANIFEST} already exists here. Use --force to replace it.")
    picks = _detect_suites(root)
    body = MANIFEST_HEADER
    for name, reason in picks:
        body += f'\n[[suite]]\nname = "{name}"   # {reason}\ntier = "fast"\n'
    body += MANIFEST_FOOTER
    path.write_text(body)

    print(f"Created {MANIFEST} in {root}")
    print("Suites added: " + ", ".join(name for name, _ in picks))
    print(
        "\nNext steps:\n"
        "  hotel test                      run the suites now\n"
        "  hotel new NAME                  add a suite that lives in this app\n"
        "  hotel install claude git agents make it run automatically"
    )
    return EXIT_PASS


def _cmd_new(args: argparse.Namespace) -> int:
    root = _root(args)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.name):
        raise ConfigError("suite names may only use letters, numbers, dots, dashes and underscores.")
    folder = root / LOCAL_SUITES_DIR / args.name
    if (folder / SUITE_FILE).exists():
        raise ConfigError(f"{folder / SUITE_FILE} already exists.")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / SUITE_FILE).write_text(SUITE_TEMPLATE.format(tier=args.tier))
    changes.list_suite_in_manifest(root, args.name, args.tier)
    print(f"Created {folder.relative_to(root) / SUITE_FILE} and listed it in {MANIFEST}.")
    print(f"Edit its checks, then run: hotel test {args.name}")
    return EXIT_PASS


def _new_test(args: argparse.Namespace) -> changes.NewTest:
    return changes.NewTest(
        suite=args.suite, name=args.name, why=args.why, run=args.run, description=args.description,
        files=_files(args), remove_files=args.remove_file, timeout=args.timeout,
        times=args.times, need=args.need,
    )


def _files(args: argparse.Namespace) -> list[Path]:
    return [Path(f).resolve() for f in args.file]


def _shown(path: Path, root: Path) -> str:
    """A path as the user should read it: relative when inside the app, full otherwise."""
    rel = os.path.relpath(path, root)
    return str(path) if rel.startswith("..") else rel


def _cmd_add(args: argparse.Namespace) -> int:
    root = _root(args)
    done = changes.add_test(root, _new_test(args), shared=args.shared, tier=args.tier)
    print(f"Added test {args.suite}/{args.name} in {_shown(done.folder, root)}")
    if done.created_suite:
        print(f"Created suite {args.suite} ({args.tier} tier) to hold it.")
    if done.listed_in_manifest:
        print(f"Listed suite {args.suite} in {MANIFEST}, so this app now runs it.")
    print(f"Recorded in {_shown(done.record, root)}")
    return EXIT_PASS


def _cmd_edit(args: argparse.Namespace) -> int:
    root = _root(args)
    done = changes.edit_test(root, _new_test(args))
    print(f"Changed test {args.suite}/{args.name} in {_shown(done.folder, root)}")
    _print_kept(done, root)
    return EXIT_PASS


def _cmd_helpers(args: argparse.Namespace) -> int:
    root = _root(args)
    done = changes.update_helpers(root, args.suite, args.why, _files(args), args.remove_file)
    verb = "Added" if done.action == "added" else "Changed"
    print(f"{verb} the helpers of suite {args.suite} in {_shown(done.folder, root)}")
    _print_kept(done, root)
    return EXIT_PASS


def _print_kept(done: changes.Change, root: Path) -> None:
    if done.kept_old is not None:
        print(f"Old version kept in {_shown(done.kept_old, root)} (it no longer runs).")
    if done.cleared:
        print(f"Removed older kept copies that git already holds: {', '.join(done.cleared)}")
    print(f"Recorded in {_shown(done.record, root)}")


def _cmd_install(args: argparse.Namespace) -> int:
    root = _root(args)
    installers = {"claude": claude.install, "git": git.install, "agents": agents.install}
    status = EXIT_PASS
    for target in dict.fromkeys(args.targets):
        try:
            print(installers[target](root))
        except ConfigError as error:
            print(f"{target}: not installed. {error}", file=sys.stderr)
            status = EXIT_USAGE
    return status


def _cmd_hook(args: argparse.Namespace) -> int:
    if args.adapter == "claude":
        return claude.hook("" if sys.stdin.isatty() else sys.stdin.read())
    return git.hook(args.stage)
