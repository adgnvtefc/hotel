"""The shared secrets check's own rules: what counts as a phone number, an email address or a
home-folder path, and what says plainly enough that it is made up. Keys are gitleaks' job;
the end-to-end tests cover them.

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


def kinds(line):
    return [kind for kind, _ in check.found_in(line)]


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


def test_without_gitleaks_nothing_passes(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(check, "gitleaks", lambda: None)
    monkeypatch.chdir(tmp_path)
    assert check.main() == 1
    assert "brew install gitleaks" in capsys.readouterr().out
