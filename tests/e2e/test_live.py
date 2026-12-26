"""End-to-end: the live tier (run only when asked), and a test that is run several times."""

import tomllib

THREE_TIERS = """
    [[suite]]
    name = "quick"
    tier = "fast"
    [[suite.check]]
    name = "a"
    run = "true"

    [[suite]]
    name = "slow"
    tier = "full"
    [[suite.check]]
    name = "b"
    run = "true"

    [[suite]]
    name = "model"
    tier = "live"
    [[suite.check]]
    name = "c"
    run = "true"
"""

# Fails the first time it is run and passes every time after: an answer that varies.
FLAKY = 'n=$(cat "$COUNTER" 2>/dev/null | wc -l); echo x >> "$COUNTER"; echo "run after $n others"; [ "$n" -ge 1 ]'


def flaky(extra):
    return f"""
    [[suite]]
    name = "model"
    tier = "live"
    [[suite.check]]
    name = "sorts"
    run = '''{FLAKY}'''
    {extra}
"""


def ran(done):
    return [name for name in ("a", "b", "c") if f"✓ {name} " in done.stdout]


def test_the_live_tier_runs_only_when_asked_for(app):
    app.write("hotel.toml", THREE_TIERS)
    assert ran(app.hotel("test")) == ["a"]
    assert ran(app.hotel("test", "--full")) == ["a", "b"]
    live = app.hotel("test", "--live")
    assert ran(live) == ["c"] and "live tier" in live.stdout
    assert ran(app.hotel("test", "model")) == ["c"]          # a suite asked for by name always runs


def test_full_and_live_cannot_be_asked_for_together(app):
    app.write("hotel.toml", THREE_TIERS)
    done = app.hotel("test", "--full", "--live")
    assert done.returncode == 2 and "not allowed with" in done.stderr


def test_a_live_suite_is_allowed_to_reach_a_live_port(app, free_port):
    app.write("hotel.toml", f"""
        [hotel]
        live_ports = [{free_port}]
        [[suite]]
        name = "model"
        tier = "live"
        [[suite.check]]
        name = "asks"
        run = "python3 -c 'import socket; print(socket.socket().connect_ex((\\"127.0.0.1\\", {free_port})))'"
    """)
    done = app.hotel("test", "--live")
    assert done.returncode == 0 and "reached for a live service" not in done.stdout


def test_a_test_run_several_times_passes_when_enough_runs_pass(app, tmp_path):
    app.write("hotel.toml", flaky("times = 3\n    need = 2"))
    done = app.hotel("test", "--live", env={"COUNTER": str(tmp_path / "count")})
    assert done.returncode == 0, done.stdout
    assert "✓ sorts" in done.stdout and "(2 of 3 runs passed, 2 needed)" in done.stdout
    log = (app.root / ".hotel/logs/model__sorts.log").read_text()
    assert log.count("--- run ") == 3 and "--- run 3 of 3 ---\nrun after        2 others" in log.replace("\t", " ")


def test_every_run_must_pass_unless_need_says_otherwise(app, tmp_path):
    app.write("hotel.toml", flaky("times = 3"))
    done = app.hotel("test", "--live", env={"COUNTER": str(tmp_path / "count")})
    assert done.returncode == 1
    assert "✗ sorts" in done.stdout and "2 of 3 runs passed" in done.stdout and "needed" not in done.stdout


def test_need_cannot_be_more_than_times(app):
    app.write("hotel.toml", flaky("times = 2\n    need = 3"))
    done = app.hotel("test", "--live")
    assert done.returncode == 2 and "`need` to be from 1 to `times`" in done.stderr


def test_add_and_edit_set_how_many_times_a_test_runs(app):
    app.write("hotel.toml", "")
    added = app.hotel("add", "sorts", "--suite", "model", "--tier", "live", "--run", "true",
                      "--description", "the sorter sorts", "--why", "kept proof", "--times", "5", "--need", "4")
    assert added.returncode == 0, added.stderr
    settings = app.root / "suites/model/sorts/test.toml"
    assert tomllib.loads(settings.read_text()) == {"description": "the sorter sorts", "run": "true", "times": 5, "need": 4}
    assert 'tier = "live"' in (app.root / "suites/model/suite.toml").read_text()
    live = app.hotel("test", "--live")
    assert "(5 of 5 runs passed, 4 needed)" in live.stdout
    assert "sorts" not in app.hotel("test", "--full").stdout

    edited = app.hotel("edit", "sorts", "--suite", "model", "--why", "all must pass", "--need", "5")
    assert edited.returncode == 0, edited.stderr
    assert tomllib.loads(settings.read_text()) == {"description": "the sorter sorts", "run": "true", "times": 5, "need": 5}
    too_many = app.hotel("add", "other", "--suite", "model", "--run", "true", "--description", "d", "--why", "w",
                         "--times", "2", "--need", "3")
    assert too_many.returncode == 2 and "--need cannot be more than --times" in too_many.stderr


def test_need_without_times_or_times_below_the_stored_need_is_refused_before_it_breaks_the_app(app):
    app.write("hotel.toml", "")
    base = ("--suite", "model", "--run", "true", "--description", "d", "--why", "w")
    alone = app.hotel("add", "one", *base, "--need", "2")
    assert alone.returncode == 2 and "--need cannot be more than --times (the test runs 1 time)" in alone.stderr
    assert not (app.root / "suites/model/one").exists()

    assert app.hotel("add", "two", *base, "--times", "5", "--need", "5").returncode == 0
    lowered = app.hotel("edit", "two", "--suite", "model", "--why", "w", "--times", "3")
    assert lowered.returncode == 2 and "--need cannot be more than --times (the test runs 3 times)" in lowered.stderr
    assert app.hotel("edit", "two", "--suite", "model", "--why", "w", "--times", "3", "--need", "3").returncode == 0
    assert app.hotel("list").returncode == 0      # the app still loads
