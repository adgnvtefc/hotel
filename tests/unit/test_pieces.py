import json

from hotel import report, state
from hotel.adapters import agents, claude
from hotel.runner import CheckResult, RunResult, SuiteResult


def test_fingerprint_changes_when_a_file_changes(app):
    source = app.write("main.py", "x = 1\n")
    before = state.fingerprint(app.root)
    assert state.fingerprint(app.root) == before
    source.write_text("x = 22\n")
    assert state.fingerprint(app.root) != before


def test_fingerprint_ignores_hotel_scratch_and_caches(app):
    app.write("main.py", "x = 1\n")
    before = state.fingerprint(app.root)
    state.save(app.root, {"anything": True})
    app.write("__pycache__/main.cpython-313.pyc", "bytes")
    app.write("node_modules/pkg/index.js", "x")
    assert state.fingerprint(app.root) == before


def test_fingerprint_sees_new_and_deleted_files(app):
    app.write("a.py", "")
    one = state.fingerprint(app.root)
    extra = app.write("b.py", "")
    two = state.fingerprint(app.root)
    extra.unlink()
    assert one != two
    assert state.fingerprint(app.root) == one


def _failing_result() -> RunResult:
    return RunResult(app="demo", tier="fast", duration=1.0, suites=[
        SuiteResult("unit", "fast", "inline", checks=[
            CheckResult("good", True, 0.1, exit_code=0, tail="should not appear"),
            CheckResult("bad", False, 0.2, exit_code=3, log=".hotel/logs/unit__bad.log", tail="AssertionError: boom"),
        ]),
    ])


def test_failure_text_shows_only_failures(app):
    text = report.failures(_failing_result())
    assert "unit › bad" in text
    assert "exit 3" in text
    assert "AssertionError: boom" in text
    assert ".hotel/logs/unit__bad.log" in text
    assert "good" not in text


def test_summary_lines():
    assert report.summary_line(_failing_result()).startswith("FAILED  1 of 2 checks")
    passing = RunResult(app="demo", tier="fast", duration=1.0, suites=[
        SuiteResult("unit", "fast", "inline", checks=[CheckResult("good", True, 0.1)]),
    ])
    assert report.summary_line(passing).startswith("PASSED  1 check in")
    assert report.summary_line(RunResult(app="demo", tier="fast")).startswith("NOTHING TO RUN")


def test_json_result_omits_tails_of_passing_checks():
    data = _failing_result().to_dict()
    checks = data["suites"][0]["checks"]
    assert data["ok"] is False
    assert checks[0]["tail"] == ""
    assert checks[1]["tail"] == "AssertionError: boom"


def test_claude_install_keeps_existing_settings_and_is_idempotent(app):
    app.write("hotel.toml", "")
    app.write(".claude/settings.json", json.dumps({
        "permissions": {"allow": ["Bash(ls:*)"]},
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo other"}]}]},
    }))
    assert "added a Stop hook" in claude.install(app.root)
    assert "already installed" in claude.install(app.root)
    data = json.loads((app.root / ".claude/settings.json").read_text())
    commands = [h["command"] for group in data["hooks"]["Stop"] for h in group["hooks"]]
    assert commands == ["echo other", "hotel hook claude"]
    assert data["permissions"] == {"allow": ["Bash(ls:*)"]}


def test_agents_section_is_added_once_and_updated_in_place(app):
    app.write("hotel.toml", "")
    app.write("AGENTS.md", "# My project\n\nExisting notes.\n")
    agents.install(app.root)
    agents.install(app.root)
    text = (app.root / "AGENTS.md").read_text()
    assert text.startswith("# My project\n\nExisting notes.\n")
    assert text.count("<!-- hotel:start -->") == 1
    assert "hotel test --full" in text
    assert "not report the work as finished" in text

    app.write("hotel.toml", '[hotel]\non_fail = "report"\n')
    agents.install(app.root)
    text = (app.root / "AGENTS.md").read_text()
    assert text.count("<!-- hotel:start -->") == 1
    assert "state clearly in your final message" in text
