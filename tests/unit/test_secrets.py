"""The shared secrets check's rules: what counts as a key, a phone number, an email address
or a home-folder path, and what says plainly enough that it is made up.

Every private-looking value here is put together from pieces, so that this file itself holds
none: hotel runs the same check on its own repo.
"""

import importlib.util
from pathlib import Path

import pytest

CHECK = Path(__file__).parents[2] / "suites" / "secrets" / "scan" / "check.py"
spec = importlib.util.spec_from_file_location("secrets_check", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

PHONE = "+1415" + "2671234"
EMAIL = "dana" + "@" + "mailbox.org"
HOME = "/" + "Users/dana"
AWS = "AKIA" + "Q7" * 8
LONG = "9f8e7d6c5b4a" + "39281706abcd"


def kinds(line):
    return [kind for kind, _ in check.found_in(line)]


@pytest.mark.parametrize("line", [
    f'aws = "{AWS}"',
    "token: gh" + "p_" + "a1B2" * 9,
    "sk" + "-ant-" + "a1B2c3D4" * 4,
    "xox" + "b-123456789012-abcdefghij",
    "-----BEGIN RSA " + "PRIVATE KEY-----",
    "Authorization: Bear" + "er " + "a1B2c3D4" * 5,
    f'API_KEY = "{LONG}"',
    f"OMLX_API_KEY={LONG}",
    f'"password": "{LONG}",',
])
def test_a_key_is_found(line):
    assert kinds(line) == ["key"]


@pytest.mark.parametrize("line", [
    'API_KEY = os.environ["OMLX_API_KEY"]',            # read from somewhere, not written down
    "token = secrets.token_urlsafe(32)",
    'API_KEY = "your-api-key-goes-here-1234"',        # says it is a placeholder
    'TOKEN = "test-token-0123456789abcdef"',          # says it is for a test
    'key = "short1"',
    "monkey = 1234567890123456",                       # a number, and no letters in it
    "sha = 9f8e7d6c5b4a39281706abcd",                  # long, but the name doesn't say it is a secret
])
def test_what_is_not_a_key(line):
    assert kinds(line) == []


@pytest.mark.parametrize("number", [PHONE, "(415) " + "267-1234", "415-267" + "-1234", "415.267" + ".1234", "+4420" + "71234567"])
def test_a_phone_number_is_found(number):
    assert kinds(f'call "{number}" today') == ["phone"]


@pytest.mark.parametrize("line", [
    'TO = "+15550001111"',                 # 555 as the area code
    "call (415) 555-0123",                 # 555 as the exchange
    'ZEROS = "+10000000000"',
    "r = (Math.imul(r, 1664525)+1013904223) >>> 0",   # arithmetic
    "when = 2026-12-18 at 19:30",
    "id = 4152671234",                     # ten bare digits: could be anything
])
def test_what_is_not_a_phone_number(line):
    assert kinds(line) == []


def test_an_email_address_is_found_unless_it_is_made_up():
    assert kinds(f"write to {EMAIL}") == ["email"]
    for made_up in ("dana@example.com", "a@b.example", "x@app.test", "noreply@anthropic.com",
                    "1234+dana@users.noreply.github.com", "pkg@1.2.3", "@media screen"):
        assert kinds(f"write to {made_up}") == [], made_up


def test_a_home_folder_path_is_found_unless_it_names_nobody():
    assert kinds(f'DATA = "{HOME}/.app/data.json"') == ["home path"]
    for nobody in ("/Users/you/.app", "/Users/Shared/x", "/Users/<name>/x", "/Users/$USER/x", "~/.app", "__HOME__/.app"):
        assert kinds(f"DATA = {nobody}") == [], nobody


def test_a_line_that_says_not_a_secret_is_left_alone():
    assert kinds(f'CONTACT = "{EMAIL}"  # {check.MARK}: the public contact address') == []


def test_one_line_can_hold_several_and_each_is_reported_once():
    assert kinds(f"{PHONE} {EMAIL} {PHONE}") == ["phone", "email"]


def test_which_files_are_read(monkeypatch):
    assert check.checked("src/app.py") and check.checked("README.md")
    assert not check.checked("vendor/lib.js") and not check.checked("web/node_modules/x/index.js")
    assert not check.checked("uv.lock") and not check.checked("web/package-lock.json")
    monkeypatch.setenv("HOTEL_SECRETS_SKIP", "data/downloads assets/original.pixil")
    assert not check.checked("data/downloads/crawl/AUTHORS") and not check.checked("assets/original.pixil")
    assert check.checked("data/downloads-notes.md") and check.checked("assets/other.pixil")
