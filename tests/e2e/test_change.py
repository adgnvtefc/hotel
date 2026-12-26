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


def check(run, name="look"):
    return f"""
    [[suite]]
    name = "quick"
    [[suite.check]]
    name = "{name}"
    run = '''{run}'''
"""


def test_a_failure_that_was_there_before_the_change_is_said_to_be_old(app):
    repo(app, check("echo two lines are too long; exit 1"))
    app.write("notes.txt", "one\ntwo\n")
    done = app.hotel("test")
    assert done.returncode == 1   # it still fails the run: hotel only says which kind it is
    assert "FAILED  1 of 1 checks" in done.stdout
    assert "quick › look: was already failing on the last commit, with the same output" in done.stdout
    assert "0 failures are new in this change" in done.stdout
    assert app.git("worktree", "list").stdout.count("\n") == 1   # the temporary copy is gone


def test_a_failure_the_change_caused_is_said_to_be_new(app):
    repo(app, check("grep -q one notes.txt"))
    app.git("checkout", "-q", "-b", "work")
    app.write("notes.txt", "nothing\n")
    app.git("commit", "-q", "-am", "second")
    done = app.hotel("test")
    assert done.returncode == 1
    assert "quick › look: new: it passes on main" in done.stdout
    assert "1 failure is new in this change" in done.stdout


def test_times_and_folders_do_not_make_two_outputs_differ(app):
    repo(app, check('echo "$PWD/notes.txt is wrong"; echo "Ran 3 tests in 0.$RANDOM s"; exit 1'))
    app.write("notes.txt", "one\ntwo\n")
    assert "with the same output" in app.hotel("test").stdout


def test_a_check_that_fails_differently_now_is_not_called_old(app):
    repo(app, check("cat notes.txt; exit 1"))
    app.write("notes.txt", "something else\n")
    done = app.hotel("test")
    assert "quick › look: also fails on the last commit, but with different output: compare" in done.stdout
    assert ".hotel/logs/quick__look.log with .hotel/logs/before/quick__look.log" in done.stdout
    assert "0 failures are new in this change, and 1 could not be told" in done.stdout
    assert (app.root / ".hotel/logs/before/quick__look.log").read_text() == "one\n"


def test_a_check_added_by_the_change_has_nothing_to_compare_with(app):
    repo(app)
    app.write("hotel.toml", """
        [[suite]]
        name = "quick"
        [[suite.check]]
        name = "ok"
        run = "true"
        [[suite.check]]
        name = "added"
        run = "exit 1"
    """)
    done = app.hotel("test")
    assert "quick › added: new check: it did not exist before this change" in done.stdout


def test_the_earlier_result_is_remembered_so_the_copy_is_made_once(app, tmp_path):
    counter = tmp_path / "ran.txt"
    repo(app, check('echo x >> "$COUNTER"; exit 1'))
    app.write("notes.txt", "one\ntwo\n")
    env = {"COUNTER": str(counter)}
    assert "was already failing" in app.hotel("test", env=env).stdout
    assert counter.read_text().count("x") == 2     # once now, once on the app as it was
    assert "was already failing" in app.hotel("test", env=env).stdout
    assert counter.read_text().count("x") == 3     # only once more: the earlier result was kept


def test_a_passing_run_compares_nothing(app, tmp_path):
    counter = tmp_path / "ran.txt"
    repo(app, check('echo x >> "$COUNTER"'))
    app.write("notes.txt", "one\ntwo\n")
    done = app.hotel("test", env={"COUNTER": str(counter)})
    assert done.returncode == 0 and "new in this change" not in done.stdout
    assert counter.read_text().count("x") == 1


def test_outside_a_repository_a_failure_is_not_compared(app):
    app.write("hotel.toml", check("exit 1"))
    done = app.hotel("test")
    assert done.returncode == 1 and "new in this change" not in done.stdout


def test_a_suite_that_starts_a_service_is_not_compared(app, free_port):
    repo(app, f"""
        [[suite]]
        name = "smoke"
        [suite.service]
        start = "python3 -m http.server {free_port} --bind 127.0.0.1"
        ready_port = {free_port}
        [[suite.check]]
        name = "look"
        run = "exit 1"
    """)
    app.write("notes.txt", "one\ntwo\n")
    assert "smoke › look: not compared: this suite starts a service" in app.hotel("test").stdout


def test_json_and_the_text_for_agents_say_whether_a_failure_is_new(app):
    repo(app, check("grep -q one notes.txt"))
    app.write("notes.txt", "nothing\n")
    data = json.loads(app.hotel("test", "--json").stdout)
    look = data["suites"][0]["checks"][0]
    assert (look["new"], look["before"]) == (True, "new: it passes on the last commit")
    blocked = app.hotel("hook", "claude", stdin=json.dumps({"cwd": str(app.root), "session_id": "s"}))
    assert blocked.returncode == 2
    assert "✗ quick › look  (exit 1; new: it passes on the last commit)" in blocked.stderr


# ---- live ports: a test may not reach the app's real, running services ----

PROBE = """
    import urllib.request
    try:
        urllib.request.urlopen("http://127.0.0.1:{port}/health", timeout=5)
    except OSError:
        print("the service looked down, carrying on")   # the test itself never notices
"""


def test_a_test_that_reaches_a_live_port_fails_its_check_even_if_it_carried_on(app, free_port):
    app.write("hotel.toml", f"""
        [hotel]
        live_ports = [{free_port}]
        [[suite]]
        name = "unit"
        [[suite.check]]
        name = "probe"
        run = "python3 probe.py"
    """)
    app.write("probe.py", PROBE.format(port=free_port))
    done = app.hotel("test")
    assert done.returncode == 1
    assert f"a test reached for a live service: port {free_port} from probe.py:4" in done.stdout
    assert "carrying on" in done.stdout                      # the command itself exited 0
    assert "hotel.toml's live_ports forbids" in (app.root / ".hotel/logs/unit__probe.log").read_text()
    assert not list((app.root / ".hotel/logs").glob("*.reached"))


def test_without_live_ports_the_same_test_is_left_alone(app, free_port):
    app.write("hotel.toml", """
        [[suite]]
        name = "unit"
        [[suite.check]]
        name = "probe"
        run = "python3 probe.py"
    """)
    app.write("probe.py", PROBE.format(port=free_port))
    assert app.hotel("test").returncode == 0


def test_a_suite_may_reach_the_service_it_starts_itself(app, free_port):
    app.write("hotel.toml", f"""
        [hotel]
        live_ports = [{free_port}]
        [[suite]]
        name = "smoke"
        [suite.service]
        start = "python3 -m http.server {free_port} --bind 127.0.0.1"
        ready_url = "http://127.0.0.1:{free_port}/"
        [[suite.check]]
        name = "fetch"
        run = "python3 -c 'import urllib.request; urllib.request.urlopen(\\"http://127.0.0.1:{free_port}/\\", timeout=5)'"
    """)
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr


def test_live_ports_must_be_port_numbers(app):
    app.write("hotel.toml", """
        [hotel]
        live_ports = ["8001"]
        [[suite]]
        name = "unit"
        [[suite.check]]
        name = "ok"
        run = "true"
    """)
    done = app.hotel("test")
    assert done.returncode == 2
    assert "live_ports must be a list of port numbers" in done.stderr
