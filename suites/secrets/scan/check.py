"""Fail when the app's files hold a secret or a personal detail that should not be in a repo.

Read by this check: every file git does not ignore, and every line added by a commit that is
on no remote yet (a key that was committed and then removed is still pushed with the history).

    key        anything gitleaks finds. Gitleaks (https://github.com/gitleaks/gitleaks) is an
               established scanner that knows the key and token formats of hundreds of
               services. Its own rules are used as they come; gitleaks.toml beside this file
               only adds the not-a-secret exemption.
    phone      a phone number
    email      an email address
    home path  a path into someone's home folder, which names the account: /Users/<name>/

Keys are left to gitleaks because security tools are not built here. Phone numbers, email
addresses and home paths are privacy, which gitleaks does not look for, so this file does.

A value is not reported when it says it is made up: a phone number with 555 as its area code
or exchange, an address at example.com or a noreply address. Gitleaks passes over keys that are
plainly not random. Any line is exempted by writing `not-a-secret` on it, which stays visible
in the file. What is found is never printed: only where it is.

Not read: files git ignores, files over 1 MB, files that are not text, lock files, and the
folders vendor/, node_modules/ and coverage/. An app that keeps someone else's files in its
repo names those folders in hotel.toml, separated by spaces:

    [[suite]]
    name = "secrets"
    env = { HOTEL_SECRETS_SKIP = "data/downloads assets/original.pixil" }
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MARK = "not-a-secret"
MAX_BYTES = 1_000_000  # larger files are data, not something written by hand
SKIP_FOLDERS = {"vendor", "node_modules", "coverage", ".git", ".hotel", ".venv"}
SKIP_NAMES = {"uv.lock", "package-lock.json"}
GITLEAKS_CONFIG = Path(__file__).with_name("gitleaks.toml")
GITLEAKS_HOMES = ("/opt/homebrew/bin/gitleaks", "/usr/local/bin/gitleaks")  # for hooks run with a short PATH
UNPUSHED = "--log-opts=--branches --not --remotes"

PHONES = [
    re.compile(r"(?<![\w+)\]])\+\d{10,15}\b"),  # not after ) or ]: that is arithmetic, as in (a*b)+1013904223
    re.compile(r"(?<![\w.-])\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}(?![\w-])"),
]
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})\b")
MADE_UP_ADDRESS = re.compile(r"(?i)(^|\.)(example\.(com|org|net)|example|test|invalid|localhost)$")
HOME = re.compile(r"/Users/([A-Za-z0-9._-]+)")
NOT_A_PERSON = {"shared", "you", "me", "name", "user", "username", "yourname", "someone"}
US_DIGITS, AREA_CODE, EXCHANGE = 10, slice(0, 3), slice(3, 6)


def found_in(line):
    """Each personal detail on this line: (kind, the text itself)."""
    if MARK in line:
        return []
    return list(dict.fromkeys(_phones(line) + _emails(line) + _home_paths(line)))


def _phones(line):
    found = [match.group(0) for pattern in PHONES for match in pattern.finditer(line)]
    return [("phone", text) for text in found if not _made_up_phone(text)]


def _emails(line):
    return [("email", match.group(0)) for match in EMAIL.finditer(line)
            if not MADE_UP_ADDRESS.search(match.group(1)) and "noreply" not in match.group(0).lower()]


def _home_paths(line):
    return [("home path", match.group(0)) for match in HOME.finditer(line) if match.group(1).lower() not in NOT_A_PERSON]


def _made_up_phone(text):
    """555 as the area code or the exchange is the convention for a number that is not real."""
    digits = re.sub(r"\D", "", text)[-US_DIGITS:]
    return "555" in (digits[AREA_CODE], digits[EXCHANGE]) or len(set(digits)) == 1


def checked(path):
    """Whether this file is read: not in a skipped folder, not a lock file, not under a path the app skips."""
    parts = Path(path).parts
    skipped_by_app = any(path == prefix or path.startswith(prefix.rstrip("/") + "/")
                         for prefix in os.environ.get("HOTEL_SECRETS_SKIP", "").split())
    return not (skipped_by_app or SKIP_FOLDERS & set(parts[:-1]) or parts[-1] in SKIP_NAMES)


def files(root):
    """The files to read, and whether this is a git repo: what git does not ignore, or everything outside git."""
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=root,
                            capture_output=True, text=True, check=False)
    in_git = listed.returncode == 0
    if in_git:
        names = listed.stdout.splitlines()
    else:
        names = [str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()]
    readable = [name for name in names if checked(name) and (root / name).is_file() and (root / name).stat().st_size <= MAX_BYTES]
    return readable, in_git


def in_files(root, names):
    """Personal details in the files: (file, line number, kind, text)."""
    problems = []
    for name in names:
        try:
            lines = (root / name).read_text(encoding="utf-8").splitlines()
        except (UnicodeDecodeError, OSError):
            continue  # not text
        for number, line in enumerate(lines, start=1):
            problems += [(name, number, kind, text) for kind, text in found_in(line)]
    return problems


def in_unpushed_commits(root):
    """Personal details on lines added by commits that are on no remote yet: (commit, file, kind, text)."""
    log = subprocess.run(["git", "log", "-p", "--no-color", "--unified=0", "--branches", "--not", "--remotes"],
                         cwd=root, capture_output=True, text=True, errors="replace", check=False)
    problems, commit, name = [], "", ""
    for line in log.stdout.splitlines() if log.returncode == 0 else []:
        if line.startswith("commit "):
            commit = line.split()[1][:7]
        elif line.startswith("+++ "):
            name = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("+") and name and checked(name):
            problems += [(commit, name, kind, text) for kind, text in found_in(line[1:])]
    return problems


def gitleaks():
    """Where gitleaks is installed, or None."""
    return shutil.which("gitleaks") or next((path for path in GITLEAKS_HOMES if Path(path).is_file()), None)


def _gitleaks(program, *args):
    """What gitleaks finds, as its own report entries. --redact keeps the values out of the report."""
    done = subprocess.run([program, *args, "--config", str(GITLEAKS_CONFIG), "--no-banner", "--redact",
                           "--report-format", "json", "--report-path", "-", "--exit-code", "0", "--log-level", "error"],
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError((done.stderr.strip().splitlines() or ["no reason given"])[-1])
    return json.loads(done.stdout or "[]")


def keys_in_files(program, root, names):
    """Keys gitleaks finds in exactly the files this check reads: (file, line number, kind, rule).

    Gitleaks is shown those files as links in an empty folder, because on its own it would also
    read what git ignores (a local .env, a folder of downloads).
    """
    by_target = {}
    with tempfile.TemporaryDirectory() as shown:
        for name in names:
            link = Path(shown, name)
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(root / name)
            by_target[str((root / name).resolve())] = name
        found = _gitleaks(program, "dir", shown, "--follow-symlinks")
    return [(by_target.get(str(Path(entry["File"]).resolve()), entry["File"]), entry["StartLine"],
             f"key ({entry['RuleID']})", entry["RuleID"]) for entry in found]


def keys_in_unpushed_commits(program, root):
    """Keys gitleaks finds in commits that are on no remote yet: (commit, file, kind, rule)."""
    found = _gitleaks(program, "git", str(root), UNPUSHED)
    return [(entry["Commit"][:7], entry["File"], f"key ({entry['RuleID']})", entry["RuleID"])
            for entry in found if checked(entry["File"])]


def main():
    root = Path.cwd()
    program = gitleaks()
    if not program:
        print("gitleaks is not installed, so nothing was checked. Install it with: brew install gitleaks")
        return 1
    names, in_git = files(root)
    try:
        now = sorted(set(in_files(root, names) + keys_in_files(program, root, names)))  # a rule can match twice on a line
        added = in_unpushed_commits(root) + keys_in_unpushed_commits(program, root) if in_git else []
    except RuntimeError as error:
        print(f"gitleaks could not finish, so nothing was checked: {error}")
        return 1
    still_there = {(name, kind, text) for name, _, kind, text in now}
    before = sorted({(commit, name, kind) for commit, name, kind, text in added if (name, kind, text) not in still_there})
    for name, number, kind, _ in now:
        print(f"{name}:{number}: {kind}")
    for commit, name, kind in before:
        print(f"{name}: {kind}, added in commit {commit} and gone from the file since. The commit is not pushed yet, and would take it along.")
    if not now and not before:
        print("No keys, phone numbers, email addresses or home-folder paths found.")
        return 0
    print(f"\n{len(now) + len(before)} found. Take each out of the repo. If one is made up, make it say so "
          f"(a 555 phone number, an address at example.com), or write {MARK} on its line.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
