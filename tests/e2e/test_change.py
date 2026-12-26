"""End-to-end: a run says how big the change is, and whether each failure is new."""

import json

PASSING = """
    [[suite]]
    name = "quick"
    [[suite.check]]
    name = "ok"
    run = "true"
"""


def repo(app, manifest=PASSING):
    app.git("init", "-q", "-b", "main")
    app.write("hotel.toml", manifest)
    app.write("notes.txt", "one\n")
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "first")


def test_a_run_says_how_big_the_change_is(app):
    repo(app)
    app.git("checkout", "-q", "-b", "work")
    app.write("notes.txt", "one\ntwo\nthree\n")
    app.write("more.txt", "a\n")
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "this change: 2 files, +3 -0 lines since the last commit" in done.stdout
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "second")
    assert "this change: 2 files, +3 -0 lines since main" in app.hotel("test").stdout


def test_a_large_change_is_called_out(app):
    repo(app)
    app.write("long.txt", "x\n" * 401)
    done = app.hotel("test")
    assert "this change: 1 file, +401 -0 lines since the last commit" in done.stdout
    assert "large change: have someone who did not write it read it before it is merged" in done.stdout


def test_with_nothing_changed_or_no_repository_there_is_no_line(app):
    app.write("hotel.toml", PASSING)
    assert "this change" not in app.hotel("test").stdout
    repo(app)
    assert "this change" not in app.hotel("test").stdout


def test_json_carries_the_change(app):
    repo(app)
    app.write("more.txt", "a\nb\n")
    data = json.loads(app.hotel("test", "--json").stdout)
    assert data["change"] == {"since": "the last commit", "files": 1, "added": 2, "removed": 0, "large": False}
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "second")
    assert json.loads(app.hotel("test", "--json").stdout)["change"] is None
