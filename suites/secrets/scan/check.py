"""Fail when the app's files hold a secret or a personal detail that should not be in a repo.

Read by this check: every file git does not ignore, and every line added by a commit that is
on no remote yet (a key that was committed and then removed is still pushed with the history).

    key        a key in a published format (AWS, GitHub, Slack, Google, sk-..., a private key
               block, a Bearer token), or a long literal given to a name that says it is a key,
               token, secret or password
    phone      a phone number
    email      an email address
    home path  a path into someone's home folder, which names the account: /Users/<name>/

A value is not reported when it says it is made up: a phone number with 555 as its area code
or exchange, an
address at example.com or a noreply address, a key whose text has "test", "fake", "example",
"dummy" or "sample" in it. Any other line is exempted by writing `not-a-secret` on it, which
stays visible in the file. What is found is never printed: only where it is.

Not read: files git ignores, files over 1 MB, files that are not text, lock files, and the
folders vendor/, node_modules/ and coverage/. An app that keeps someone else's files in its
repo names those folders in hotel.toml, separated by spaces:

    [[suite]]
    name = "secrets"
    env = { HOTEL_SECRETS_SKIP = "data/downloads assets/original.pixil" }
"""

import os
import re
import subprocess
import sys
from pathlib import Path

MARK = "not-a-secret"
MAX_BYTES = 1_000_000  # larger files are data, not something written by hand
SKIP_FOLDERS = {"vendor", "node_modules", "coverage", ".git", ".hotel", ".venv"}
SKIP_NAMES = {"uv.lock", "package-lock.json"}
MADE_UP = re.compile(r"test|fake|example|dummy|sample|placeholder|xxxx|your|changeme", re.I)

KEYS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bBearer\s+([A-Za-z0-9._~+/-]{30,})"),
]
# NAME = "value" or NAME: value, where NAME says it is a secret and the value is one long literal.
NAMED = re.compile(r"(?i)\b[a-z0-9_.-]*(?:key|token|secret|password|passwd)[a-z0-9_]*[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9+/_=-]{16,})[\"']?\s*(?:[,;#]|$)")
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
    """Each thing on this line that should not be in a repo: (kind, the text itself)."""
    if MARK in line:
        return []
    return list(dict.fromkeys(_keys(line) + _phones(line) + _emails(line) + _home_paths(line)))


def _keys(line):
    found = [match.group(0) for pattern in KEYS for match in pattern.finditer(line)]
    found += [value for value in NAMED.findall(line) if re.search(r"\d", value) and re.search(r"[A-Za-z]", value)]
    return [("key", text) for text in found if not MADE_UP.search(text)]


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
    """The files to read: what git does not ignore, or everything when this is not a git repo."""
    listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=root,
                            capture_output=True, text=True, check=False)
    if listed.returncode == 0:
        names = listed.stdout.splitlines()
    else:
        names = [str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()]
    return [name for name in names if checked(name) and (root / name).is_file() and (root / name).stat().st_size <= MAX_BYTES]


def in_files(root):
    problems = []
    for name in files(root):
        try:
            lines = (root / name).read_text(encoding="utf-8").splitlines()
        except (UnicodeDecodeError, OSError):
            continue  # not text
        for number, line in enumerate(lines, start=1):
            problems += [(name, number, kind, text) for kind, text in found_in(line)]
    return problems


def in_unpushed_commits(root):
    """Lines added by commits that are on no remote yet: (commit, file, kind, text)."""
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


def main():
    root = Path.cwd()
    now = in_files(root)
    still_there = {(name, kind, text) for name, _, kind, text in now}
    before = sorted({(commit, name, kind) for commit, name, kind, text in in_unpushed_commits(root)
                     if (name, kind, text) not in still_there})
    for name, number, kind, _ in now:
        print(f"{name}:{number}: {kind}")
    for commit, name, kind in before:
        print(f"{name}: {kind}, added in commit {commit} and gone from the file since. The commit is not pushed yet, and would take it along.")
    if not now and not before:
        print("No keys, phone numbers, email addresses or home-folder paths found.")
        return 0
    print(f"\n{len(now) + len(before)} found. Take each out of the repo. If one is made up, make it say so "
          f"(a 555 phone number, an address at example.com, a key with \"test\" in it), or write {MARK} on its line.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
