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


# hotel never runs old code again. Every run files its results under git's id for the code
# it ran on, so "was it failing before?" is answered from the run that really happened there.

def test_a_failure_that_was_there_before_the_change_is_said_to_be_old(app):
    repo(app, check("echo two lines are too long; exit 1"))
    assert "new in this change" not in app.hotel("test").stdout   # nothing has changed yet: nothing to compare
    app.write("notes.txt", "one\ntwo\n")
    done = app.hotel("test")
    assert done.returncode == 1   # it still fails the run: hotel only says which kind it is
    assert "FAILED  1 of 1 checks" in done.stdout
    assert "quick › look: was already failing on the last commit, with the same output (20" in done.stdout
    assert "0 failures are new in this change" in done.stdout


def test_a_failure_the_change_caused_is_said_to_be_new(app):
    repo(app, check("grep -q one notes.txt"))
    assert app.hotel("test").returncode == 0
    app.git("checkout", "-q", "-b", "work")
    app.write("notes.txt", "nothing\n")
    app.git("commit", "-q", "-am", "second")
    done = app.hotel("test")
    assert done.returncode == 1
    assert "quick › look: new: it passed on main (20" in done.stdout
    assert "1 failure is new in this change" in done.stdout


def test_if_hotel_never_ran_on_the_earlier_code_it_says_so_and_guesses_nothing(app):
    repo(app, check("grep -q one notes.txt"))
    app.write("notes.txt", "nothing\n")
    done = app.hotel("test")
    assert "quick › look: not known: hotel has not run this check on the last commit as it is now" in done.stdout
    assert "0 failures are new in this change, and 1 could not be told" in done.stdout


def test_work_that_was_tested_just_before_it_was_committed_counts(app):
    repo(app, check("grep -q one notes.txt"))
    app.write("more.txt", "x\n")
    assert app.hotel("test").returncode == 0     # tested with the work uncommitted...
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "second")       # ...and committed exactly as tested
    app.write("notes.txt", "nothing\n")
    assert "new: it passed on the last commit" in app.hotel("test").stdout


def test_a_check_that_fails_differently_now_is_not_called_the_same_failure(app):
    repo(app, check("cat notes.txt; exit 1"))
    app.hotel("test")
    app.write("notes.txt", "something else\n")
    done = app.hotel("test")
    assert "quick › look: was already failing on the last commit, but its output has changed since" in done.stdout
    assert "0 failures are new in this change, and 1 could not be told" in done.stdout


def test_a_check_that_needs_files_git_ignores_is_judged_on_the_real_run(app):
    # The case a bare copy of the old code gets wrong: it would lack build/, fail for that
    # reason with the same word, and the new failure would be excused as an old one.
    repo(app, check("test -f build/data.txt || { echo FAILED; exit 1; }; grep -q one notes.txt || { echo FAILED; exit 1; }"))
    app.write(".gitignore", "build/\n")
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "ignore build")
    app.write("build/data.txt", "built\n")
    assert app.hotel("test").returncode == 0
    app.write("notes.txt", "nothing\n")
    done = app.hotel("test")
    assert "new: it passed on the last commit" in done.stdout and "1 failure is new" in done.stdout


def test_a_branch_in_another_folder_reads_what_was_found_in_the_main_one(app, tmp_path):
    from conftest import AppDir
    repo(app, check('echo "$PWD/notes.txt is wrong"; echo "Ran 3 tests in 0.$RANDOM s"; exit 1'))
    app.hotel("test")                                # the main folder, on main
    app.git("worktree", "add", "-q", "-b", "work", str(tmp_path / "linked"))
    linked = AppDir(tmp_path / "linked")
    linked.write("notes.txt", "one\ntwo\n")
    linked.git("commit", "-q", "-am", "second")
    done = linked.hotel("test")
    # the folder's name and the time taken differ between the two runs: neither counts as a difference
    assert "was already failing on main, with the same output" in done.stdout


def test_two_apps_in_one_repository_do_not_read_each_others_results(app):
    from conftest import AppDir
    one = check("grep -q good code.txt || { echo FAILED; exit 1; }")
    app.write("a/hotel.toml", one)
    app.write("b/hotel.toml", one)
    app.write("a/code.txt", "bad\n")
    app.write("b/code.txt", "good\n")
    app.git("init", "-q", "-b", "main")
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "first")
    a, b = AppDir(app.root / "a"), AppDir(app.root / "b")
    a.hotel("test")
    b.hotel("test")
    b.write("code.txt", "bad\n")
    assert "new: it passed on the last commit" in b.hotel("test").stdout
    assert "was already failing on the last commit, with the same output" in a.hotel("test").stdout


def test_with_several_runs_the_whole_output_is_compared_not_only_its_end(app, tmp_path):
    long_pass = "for i in $(seq 1 60); do echo passing line $i; done"
    script = f'n=$(cat "$COUNTER" 2>/dev/null | wc -l); echo x >> "$COUNTER"; if [ "$n" -eq 0 ]; then cat why.txt; exit 1; fi; {long_pass}'
    repo(app, check(script).replace("run = ", "times = 2\n    run = "))
    app.write("why.txt", "the database is not set up\n")
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "why")
    app.hotel("test", env={"COUNTER": str(tmp_path / "first")})
    app.write("why.txt", "the new code divides by zero\n")
    done = app.hotel("test", env={"COUNTER": str(tmp_path / "second")})
    assert "1 of 2 runs passed" in done.stdout
    assert "but its output has changed since" in done.stdout and "with the same output" not in done.stdout


def test_a_damaged_memory_is_not_known_and_does_not_break_the_run(app):
    repo(app, check("exit 1"))
    app.hotel("test")
    (app.root / ".git/hotel-results.json").write_text('{"x": {"at": "y", "checks": {"k": "z"}}}')
    app.write("notes.txt", "one\ntwo\n")
    done = app.hotel("test")
    assert done.returncode == 1 and "Traceback" not in done.stderr
    assert "not known" in done.stdout


def test_outside_a_repository_a_failure_is_not_compared(app):
    app.write("hotel.toml", check("exit 1"))
    done = app.hotel("test")
    assert done.returncode == 1 and "new in this change" not in done.stdout


def test_json_and_the_claude_hook_say_whether_a_failure_is_new_and_how_big_the_change_is(app):
    repo(app, check("grep -q one notes.txt"))
    app.hotel("test")
    app.write("notes.txt", "nothing\n")
    data = json.loads(app.hotel("test", "--json").stdout)
    look = data["suites"][0]["checks"][0]
    assert look["new"] is True and look["before"].startswith("new: it passed on the last commit")
    blocked = app.hotel("hook", "claude", stdin=json.dumps({"cwd": str(app.root), "session_id": "s"}))
    assert blocked.returncode == 2
    assert "✗ quick › look  (exit 1; new: it passed on the last commit" in blocked.stderr
    assert "1 failure is new in this change" in blocked.stderr
    assert "this change: 1 file, +1 -1 lines since the last commit" in blocked.stderr


def test_the_claude_hook_says_when_a_passing_change_is_large(app):
    repo(app)
    app.write("long.txt", "x\n" * 401)
    done = app.hotel("hook", "claude", stdin=json.dumps({"cwd": str(app.root), "session_id": "s"}))
    said = json.loads(done.stdout)["systemMessage"]
    assert "PASSED" in said and "this change: 1 file, +401" in said and "large change" in said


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


def test_nothing_a_suite_or_a_check_sets_can_switch_the_guard_off(app, free_port):
    app.write("hotel.toml", f"""
        [hotel]
        live_ports = [{free_port}]
        [[suite]]
        name = "unit"
        env = {{ PYTHONPATH = "lib", HOTEL_LIVE_PORTS = "" }}
        [[suite.check]]
        name = "probe"
        run = "python3 probe.py"
        env = {{ PYTHONPATH = "lib", HOTEL_GUARD_LOG = "/dev/null" }}
    """)
    app.write("probe.py", PROBE.format(port=free_port))
    done = app.hotel("test")
    assert done.returncode == 1
    assert f"a test reached for a live service: port {free_port} from probe.py:4" in done.stdout


def test_a_live_service_that_is_already_running_is_never_tested_against(app, free_port):
    import socket
    app.write("hotel.toml", f"""
        [hotel]
        live_ports = [{free_port}]
        [[suite]]
        name = "smoke"
        [suite.service]
        start = "python3 -m http.server {free_port} --bind 127.0.0.1"
        ready_port = {free_port}
        [[suite.check]]
        name = "fetch"
        run = "echo the tests ran"
    """)
    with socket.socket() as real:            # the real app, already up on its live port
        real.bind(("127.0.0.1", free_port))
        real.listen()
        done = app.hotel("test")
    assert done.returncode == 1
    assert f"port {free_port} is one of this app's live ports and something already answers on it" in done.stdout
    assert "the tests ran" not in done.stdout and "✓ fetch" not in done.stdout


def test_a_service_the_suite_started_is_caught_reaching_a_live_port(app, free_port):
    import socket
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        live = other.getsockname()[1]
    app.write("server.py", f"""
        import http.server, socket
        print("at start-up, the live service answered with", socket.socket().connect_ex(("127.0.0.1", {live})), flush=True)
        http.server.HTTPServer(("127.0.0.1", {free_port}), http.server.SimpleHTTPRequestHandler).serve_forever()
    """)
    app.write("hotel.toml", f"""
        [hotel]
        live_ports = [{live}, {free_port}]
        [[suite]]
        name = "smoke"
        [suite.service]
        start = "python3 server.py"
        ready_port = {free_port}
        [[suite.check]]
        name = "fetch"
        run = "true"
    """)
    done = app.hotel("test")
    assert done.returncode == 1
    assert "✓ fetch" in done.stdout
    assert "✗ service" in done.stdout and f"it reached for a live service: port {live} from server.py:3" in done.stdout


def test_a_check_that_runs_hotel_on_another_folder_keeps_its_own_apps_list(app, free_port):
    app.write("inner/hotel.toml", """
        [[suite]]
        name = "unit"
        [[suite.check]]
        name = "probe"
        run = "python3 probe.py"
    """)
    app.write("inner/probe.py", PROBE.format(port=free_port))
    app.write("hotel.toml", f"""
        [hotel]
        live_ports = [{free_port}]
        [[suite]]
        name = "outer"
        [[suite.check]]
        name = "runs-hotel"
        run = "{{python}} -m hotel test --app inner"
    """)
    done = app.hotel("test")
    assert done.returncode == 1
    assert f"a test reached for a live service: port {free_port} from probe.py:4" in done.stdout


def test_a_ready_url_with_an_impossible_port_is_a_failed_service_not_a_crash(app):
    app.write("hotel.toml", """
        [hotel]
        live_ports = [8001]
        [[suite]]
        name = "smoke"
        [suite.service]
        start = "sleep 5"
        ready_url = "http://localhost:99999/health"
        ready_timeout = 1
        [[suite.check]]
        name = "fetch"
        run = "true"
    """)
    done = app.hotel("test")
    assert done.returncode == 1 and "Traceback" not in done.stderr
    assert "✗ service" in done.stdout


def test_inside_a_git_commit_what_is_staged_and_what_is_not_are_left_exactly_as_they_were(app):
    repo(app)
    assert app.hotel("install", "git").returncode == 0
    app.write("notes.txt", "staged\n")
    app.git("add", "notes.txt")
    app.write("notes.txt", "staged\nnot staged\n")
    app.write("stray.txt", "never added\n")
    done = app.git("commit", "-q", "-m", "only the staged line")     # the pre-commit hook runs hotel
    assert done.returncode == 0, done.stdout + done.stderr
    assert app.git("show", "HEAD:notes.txt").stdout == "staged\n"
    assert app.git("status", "--porcelain").stdout.split() == ["M", "notes.txt", "??", "stray.txt"]
    assert (app.root / "notes.txt").read_text() == "staged\nnot staged\n"
