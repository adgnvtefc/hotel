"""End-to-end: run the real `hotel` command against throwaway apps and check what it does."""

import json
import secrets
import shutil
import socket
import string
from pathlib import Path

import pytest

PASSING = """
    [[suite]]
    name = "quick"
    tier = "fast"
    [[suite.check]]
    name = "always-ok"
    run = "echo fine"
"""

FAILING = """
    [[suite]]
    name = "quick"
    tier = "fast"
    [[suite.check]]
    name = "ok-first"
    run = "true"
    [[suite.check]]
    name = "broken"
    run = "echo the-reason-it-broke; exit 7"
"""


def test_passing_app_exits_zero(app):
    app.write("hotel.toml", PASSING)
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "✓ always-ok" in done.stdout
    assert "PASSED  1 check" in done.stdout


def test_failing_check_exits_one_and_shows_why(app):
    app.write("hotel.toml", FAILING)
    done = app.hotel("test")
    assert done.returncode == 1
    assert "✓ ok-first" in done.stdout
    assert "✗ broken" in done.stdout
    assert "exit 7" in done.stdout
    assert "the-reason-it-broke" in done.stdout
    assert "FAILED  1 of 2 checks" in done.stdout
    assert "the-reason-it-broke" in (app.root / ".hotel/logs/quick__broken.log").read_text()


def test_no_manifest_is_a_usage_error(app):
    done = app.hotel("test")
    assert done.returncode == 2
    assert "hotel init" in done.stderr


def test_full_tier_only_runs_when_asked(app):
    app.write("hotel.toml", PASSING + """
        [[suite]]
        name = "slow"
        tier = "full"
        [[suite.check]]
        name = "expensive"
        run = "exit 1"
    """)
    assert app.hotel("test").returncode == 0
    full = app.hotel("test", "--full")
    assert full.returncode == 1
    assert "✗ expensive" in full.stdout
    named = app.hotel("test", "slow")
    assert named.returncode == 1
    assert "always-ok" not in named.stdout


def test_json_output_is_machine_readable(app):
    app.write("hotel.toml", FAILING)
    done = app.hotel("test", "--json")
    data = json.loads(done.stdout)
    assert done.returncode == 1
    assert data["ok"] is False
    broken = data["suites"][0]["checks"][1]
    assert (broken["name"], broken["exit_code"]) == ("broken", 7)
    assert "the-reason-it-broke" in broken["tail"]
    assert json.loads((app.root / ".hotel/last-run.json").read_text()) == data


def test_check_that_hangs_is_stopped_at_its_timeout(app):
    app.write("hotel.toml", """
        [[suite]]
        name = "quick"
        [[suite.check]]
        name = "hangs"
        run = "sleep 30"
        timeout = 1
    """)
    done = app.hotel("test")
    assert done.returncode == 1
    assert "timed out after 1s" in done.stdout


def test_fail_fast_stops_after_first_failure(app):
    app.write("hotel.toml", """
        [[suite]]
        name = "quick"
        [[suite.check]]
        name = "first"
        run = "exit 1"
        [[suite.check]]
        name = "second"
        run = "true"
    """)
    done = app.hotel("test", "--fail-fast")
    assert done.returncode == 1
    assert "second" not in done.stdout


def test_if_changed_skips_until_a_file_is_edited(app):
    app.write("hotel.toml", PASSING)
    source = app.write("main.py", "x = 1\n")
    assert "PASSED" in app.hotel("test", "--if-changed").stdout
    assert "SKIPPED" in app.hotel("test", "--if-changed").stdout
    assert "PASSED" in app.hotel("test").stdout  # without the flag it always runs
    source.write_text("x = 2222\n")
    assert "PASSED" in app.hotel("test", "--if-changed").stdout


def _failed_tests(done) -> set[str]:
    return {line.split()[1] for line in done.stdout.splitlines() if line.strip().startswith("✗")}


def test_shared_python_lint_suite_passes_clean_code_and_names_what_is_wrong(app):
    app.write("hotel.toml", '[[suite]]\nname = "python-lint"\n')
    app.write("good.py", "MAX_RETRIES = 7\n\n\ndef too_many(retries):\n    return retries > MAX_RETRIES\n")
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASSED  1 check" in done.stdout

    app.write("pkg/magic.py", "def too_many(retries):\n    return retries > 7\n")
    done = app.hotel("test")
    assert done.returncode == 1
    assert _failed_tests(done) == {"rules"}
    assert "pkg/magic.py:2" in done.stdout and "PLR2004" in done.stdout


# Put together from pieces, or made fresh on each run, so this file holds no phone number or key itself.
A_PHONE = "+1415" + "2671234"
A_KEY = "gh" + "p_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


def test_shared_secrets_suite_says_where_something_private_is_and_never_what_it_is(app):
    app.write("hotel.toml", '[[suite]]\nname = "secrets"\n')
    app.write("notify.py", 'TO = "+15550001111"  # 555: made up\n')
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr

    app.write("notify.py", f'# who gets the text\nTO = "{A_PHONE}"\n')
    done = app.hotel("test")
    assert done.returncode == 1
    assert _failed_tests(done) == {"scan"}
    assert "notify.py:2: phone" in done.stdout and A_PHONE not in done.stdout

    app.write("notify.py", f'TO = "{A_PHONE}"  # not-a-secret: the office line, on the website\n')
    assert app.hotel("test").returncode == 0


def test_secrets_suite_finds_a_key_that_was_committed_and_removed_until_it_is_pushed(app, tmp_path):
    app.write("hotel.toml", '[[suite]]\nname = "secrets"\n')
    app.git("init", "-q", "-b", "main")
    app.write("config.py", f'KEY = "{A_KEY}"\n')
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "add config")
    app.write("config.py", 'import os\n\nKEY = os.environ["KEY"]\n')
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "read the key from the environment")
    done = app.hotel("test")
    assert done.returncode == 1  # gone from the file, but the commit that added it would be pushed
    assert "config.py: key (github-pat), added in commit" in done.stdout and A_KEY not in done.stdout

    remote = tmp_path / "remote.git"
    app.git("init", "-q", "--bare", str(remote))
    app.git("remote", "add", "origin", str(remote))
    app.git("push", "-q", "origin", "main")
    assert app.hotel("test").returncode == 0  # already pushed: this check is about what a push would add


def test_secrets_suite_finds_keys_with_gitleaks_in_the_files_git_keeps(app):
    app.write("hotel.toml", '[[suite]]\nname = "secrets"\n')
    app.git("init", "-q", "-b", "main")
    app.write(".gitignore", ".env\n")
    app.write(".env", f"TOKEN={A_KEY}\n")  # ignored by git: never pushed, so not reported
    app.write("deploy.py", f'TOKEN = "{A_KEY}"  # not-a-secret: revoked, kept to show the format\n')
    assert app.hotel("test").returncode == 0

    app.write("deploy.py", f'# the deploy token\nTOKEN = "{A_KEY}"\n')
    done = app.hotel("test")
    assert done.returncode == 1
    assert "deploy.py:2: key (github-pat)" in done.stdout and A_KEY not in done.stdout
    assert ".env" not in done.stdout


def test_secrets_suite_skips_the_paths_an_app_names(app):
    app.write("downloads/AUTHORS", "Dana <dana" + "@" + "mailbox.org>\n")
    app.write("hotel.toml", '[[suite]]\nname = "secrets"\n')
    assert app.hotel("test").returncode == 1
    app.write("hotel.toml", '[[suite]]\nname = "secrets"\nenv = { HOTEL_SECRETS_SKIP = "downloads" }\n')
    assert app.hotel("test").returncode == 0


def test_python_lint_allows_literal_numbers_in_test_files(app):
    app.write("hotel.toml", '[[suite]]\nname = "python-lint"\n')
    app.write("tests/test_math.py", "def test_sum():\n    assert 2 + 2 == 4\n")
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr


# One function with more paths through it than the rules allow, in each language.
_CASES = "abcdefghijklmnop"
MANY_PATHS_PY = (
    "def f(x):\n"
    + "".join(f"    if x == '{c}':\n        return '{c}'\n" for c in _CASES)
    + "    return ''\n"
)
MANY_PATHS_JS = (
    "export function f(x) {\n"
    + "".join(f"  if (x === '{c}') {{\n    return '{c}';\n  }}\n" for c in _CASES)
    + "  return '';\n}\n"
)


@pytest.mark.parametrize("code, expected", [
    ("def broken(:\n    pass\n", "invalid-syntax"),
    ("import os\n", "F401"),
    ("def f():\n    try:\n        return 1\n    except:\n        return 2\n", "E722"),
    ("def f():\n    breakpoint()\n", "T100"),
    ("def BadName():\n    return None\n", "N802"),
    ("def f(items=[]):\n    return items\n", "B006"),
    ('COLOURS = {"red": 1, "red": 2}\n', "F601"),
    ('def f(name):\n    return "%s %s" % (name,)\n', "F507"),
    ("def f(value):\n    return value == None\n", "E711"),
    ("def f(text):\n    return eval(text)\n", "S307"),
    ("def f(db, name):\n    return db.execute(f\"SELECT * FROM people WHERE name = '{name}'\")\n", "S608"),
    ("def f(a, b, c, d, e, g):\n    return a, b, c, d, e, g\n", "PLR0913"),
    (MANY_PATHS_PY, "C901"),
    ("import os  # noqa\n", "PGH004"),
])
def test_each_python_lint_rule_catches_its_own_problem(app, code, expected):
    app.write("hotel.toml", '[[suite]]\nname = "python-lint"\n')
    app.write("pkg/thing.py", code)
    done = app.hotel("test")
    assert done.returncode == 1
    assert "pkg/thing.py:" in done.stdout and expected in done.stdout, done.stdout


def test_python_lint_allows_an_except_that_only_passes(app):
    app.write("hotel.toml", '[[suite]]\nname = "python-lint"\n')
    app.write("pkg/thing.py", "def f(run):\n    try:\n        run()\n    except ValueError:\n        pass\n")
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr


def test_python_lint_allows_a_function_in_a_loop(app):
    app.write("hotel.toml", '[[suite]]\nname = "python-lint"\n')
    app.write("pkg/thing.py", "def f(rows):\n    out = []\n    for row in rows:\n        out.append(sorted(row, key=lambda c: c != row[0]))\n    return out\n")
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr


def test_python_lint_skips_kept_old_versions_of_replaced_tests(app):
    app.write("hotel.toml", '[[suite]]\nname = "python-lint"\n')
    app.write("suites/flows/signup_old/test_signup.py", "import os\n")
    assert app.hotel("test").returncode == 0


JS_LINT = '[[suite]]\nname = "js-lint"\n'
ESLINT = Path(__file__).parents[2] / "suites" / "js-lint" / "node_modules" / "eslint"
needs_eslint = pytest.mark.skipif(
    not ESLINT.is_dir() or shutil.which("node") is None,
    reason="ESLint is not installed. Run once: npm install --prefix suites/js-lint",
)


@needs_eslint
def test_shared_js_lint_suite_passes_clean_code_and_names_what_is_wrong(app):
    app.write("hotel.toml", JS_LINT)
    app.write("good.js", "const MAX_RETRIES = 7;\n\nexport function tooMany(retries) {\n  return retries > MAX_RETRIES;\n}\n")
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASSED  1 check" in done.stdout

    app.write("src/magic.js", "export function tooMany(retries) {\n  return retries > 7;\n}\n")
    done = app.hotel("test")
    assert done.returncode == 1
    assert _failed_tests(done) == {"rules"}
    assert "src/magic.js" in done.stdout and "Magic number in a comparison" in done.stdout


@needs_eslint
def test_js_lint_allows_literal_numbers_in_test_files_and_outside_comparisons(app):
    app.write("hotel.toml", JS_LINT)
    app.write("test/math.test.js", "export function check(sum) {\n  return sum === 4;\n}\n")
    app.write("timing.js", "export const delays = [250, 500].map((ms) => ms * 2);\n")
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr


@needs_eslint
@pytest.mark.parametrize("code, expected", [
    ("export function broken( {\n", "Parsing error"),
    ('import { join } from "node:path";\n', "no-unused-vars"),
    ("export function f() {\n  return missing();\n}\n", "no-undef"),
    ("export function f(ok) {\n  if (ok) {\n  }\n}\n", "no-empty"),
    ("export function f() {\n  debugger;\n}\n", "no-debugger"),
    ("export function f() {\n  const my_value = 1;\n  return my_value;\n}\n", "camelcase"),
    ("export function f(a, b) {\n  return a == b;\n}\n", "eqeqeq"),
    ("export function f() {\n  var count = 2;\n  return count;\n}\n", "no-var"),
    ("export function f(text) {\n  return eval(text);\n}\n", "no-eval"),
    ("export function f(a, b, c, d, e, g) {\n  return [a, b, c, d, e, g];\n}\n", "max-params"),
    (MANY_PATHS_JS, "complexity"),
    ("// eslint-disable-next-line no-debugger\nexport const ready = true;\n", "Unused eslint-disable directive"),
    ('import test from "node:test";\n\ntest.only("adds", () => {});\n', "Take .only off"),
])
def test_each_js_lint_rule_catches_its_own_problem(app, code, expected):
    app.write("hotel.toml", JS_LINT)
    app.write("src/thing.js", code)
    done = app.hotel("test")
    assert done.returncode == 1
    assert "src/thing.js" in done.stdout and expected in done.stdout, done.stdout


@needs_eslint
def test_js_lint_allows_an_empty_catch(app):
    app.write("hotel.toml", JS_LINT)
    app.write("src/thing.js", "export function f(run) {\n  try {\n    run();\n  } catch {\n  }\n}\n")
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr


@needs_eslint
def test_js_lint_skips_files_git_ignores(app):
    app.write("hotel.toml", JS_LINT)
    app.write(".gitignore", "data/\n")
    app.write("data/scratch.js", "this is not javascript (\n")
    assert app.git("init", "-q").returncode == 0
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr


@needs_eslint
def test_js_lint_allows_a_function_in_a_loop_and_dropping_a_key(app):
    app.write("hotel.toml", JS_LINT)
    app.write("src/thing.js", (
        "export function f(rows) {\n  let total = 0;\n  for (const row of rows) {\n"
        "    total += row.filter((cell) => cell > total).length;\n  }\n  return total;\n}\n"
        "export const withoutFrom = ({ from, ...art }) => art;\n"))
    done = app.hotel("test")
    assert done.returncode == 0, done.stdout + done.stderr


@needs_eslint
def test_js_lint_skips_installed_packages_and_kept_old_versions(app):
    app.write("hotel.toml", JS_LINT)
    app.write("node_modules/dep/index.js", "this is not javascript (\n")
    app.write("suites/flows/signup_old/signup.js", "this is not javascript (\n")
    assert app.hotel("test").returncode == 0


@needs_eslint
def test_js_lint_passes_an_app_with_no_javascript(app):
    app.write("hotel.toml", JS_LINT)
    app.write("README.md", "nothing to check\n")
    assert app.hotel("test").returncode == 0


def test_init_detects_a_javascript_project(app):
    app.write("package.json", '{"name": "demo"}\n')
    done = app.hotel("init")
    assert done.returncode == 0
    assert "js-lint, node-scripts, secrets" in done.stdout


def test_app_suite_can_use_scripts_kept_in_its_own_folder(app):
    app.write("hotel.toml", '[[suite]]\nname = "rules"\n')
    app.write("suites/rules/suite.toml", """
        [[check]]
        name = "has-readme"
        run = "{python} {suite_dir}/check.py"
    """)
    app.write("suites/rules/check.py", """
        import os, sys
        root = os.environ["HOTEL_APP_ROOT"]
        sys.exit(0 if os.path.exists(os.path.join(root, "README.md")) else "README.md is missing")
    """)
    done = app.hotel("test")
    assert done.returncode == 1
    assert "README.md is missing" in done.stdout
    app.write("README.md", "# hi\n")
    assert app.hotel("test").returncode == 0


def _port_is_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _smoke_manifest(port: int, path: str = "") -> str:
    return f"""
        [[suite]]
        name = "smoke"
        use = "http-smoke"
        tier = "full"
        env = {{ HOTEL_SMOKE_URLS = "http://127.0.0.1:{port}/{path}" }}
        [suite.service]
        start = "{{python}} -m http.server {port} --bind 127.0.0.1"
        ready_url = "http://127.0.0.1:{port}/"
        ready_timeout = 20
    """


def test_end_to_end_suite_starts_the_app_tests_it_and_stops_it(app, free_port):
    app.write("hotel.toml", _smoke_manifest(free_port, "index.html"))
    app.write("index.html", "<h1>hello</h1>")
    done = app.hotel("test", "--full")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "✓ service" in done.stdout and "started" in done.stdout
    assert "✓ urls" in done.stdout
    assert not _port_is_open(free_port), "the service was left running"


def test_end_to_end_suite_fails_when_the_app_serves_an_error(app, free_port):
    app.write("hotel.toml", _smoke_manifest(free_port, "missing-page"))
    done = app.hotel("test", "--full")
    assert done.returncode == 1
    assert "FAIL  404" in done.stdout
    assert not _port_is_open(free_port), "the service was left running"


def test_service_that_never_starts_fails_the_suite(app, free_port):
    app.write("hotel.toml", f"""
        [[suite]]
        name = "smoke"
        tier = "full"
        [suite.service]
        start = "echo cannot-start-the-app; exit 3"
        ready_port = {free_port}
        ready_timeout = 10
        [[suite.check]]
        name = "never-runs"
        run = "true"
    """)
    done = app.hotel("test", "--full")
    assert done.returncode == 1
    assert "✗ service" in done.stdout
    assert "cannot-start-the-app" in done.stdout
    assert "never-runs" not in done.stdout


def test_init_detects_a_python_project(app):
    app.write("pyproject.toml", "[project]\nname = 'demo'\n")
    app.write("tests/test_ok.py", "def test_ok():\n    assert True\n")
    done = app.hotel("init")
    assert done.returncode == 0
    assert "python-lint, python-tests, secrets" in done.stdout
    listing = app.hotel("list")
    assert "python-lint" in listing.stdout and "http-smoke" in listing.stdout
    assert app.hotel("init").returncode == 2  # refuses to overwrite


def test_new_creates_a_runnable_app_suite(app):
    app.write("hotel.toml", PASSING)
    assert app.hotel("new", "checkout-flow", "--tier", "full").returncode == 0
    assert (app.root / "suites/checkout-flow/suite.toml").is_file()
    done = app.hotel("test", "checkout-flow")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "✓ example" in done.stdout
    assert app.hotel("test").stdout.count("example") == 0  # full tier, so not in the fast run


# --- adding and replacing tests -----------------------------------------------------------

def _add(app, name="has-readme", suite="rules", run="test -f README.md", **extra):
    args = ["add", name, "--suite", suite, "--run", run,
            "--description", "The app has a README.", "--why", "Every app should explain itself."]
    return app.hotel(*args, *extra.pop("more", []), **extra)


def test_add_creates_a_test_lists_its_suite_and_records_why(app):
    app.write("hotel.toml", PASSING)
    done = _add(app)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Added test rules/has-readme in suites/rules/has-readme" in done.stdout
    assert "Recorded in suites/changes.txt" in done.stdout
    record = (app.root / "suites/changes.txt").read_text().splitlines()
    assert record[-1].split(" | ")[1:] == ["added ", "rules/has-readme", "Every app should explain itself."]

    listing = app.hotel("list")
    assert "- has-readme  The app has a README." in listing.stdout
    failing = app.hotel("test")
    assert failing.returncode == 1 and "✗ has-readme" in failing.stdout
    app.write("README.md", "# hi\n")
    assert "✓ has-readme" in app.hotel("test").stdout


def test_add_refuses_to_overwrite_an_existing_test(app):
    app.write("hotel.toml", PASSING)
    assert _add(app).returncode == 0
    again = _add(app, run="true")
    assert again.returncode == 2
    assert "hotel edit" in again.stderr
    assert 'run = "test -f README.md"' in (app.root / "suites/rules/has-readme/test.toml").read_text()


def test_add_copies_the_files_a_test_needs_into_its_folder(app):
    app.write("hotel.toml", PASSING)
    script = app.write("scratch/check.py", "import sys\nsys.exit('script-ran-and-failed')\n")
    done = _add(app, run="{python} {test_dir}/check.py", more=["--file", str(script)])
    assert done.returncode == 0, done.stdout + done.stderr
    script.unlink()  # the copy inside the test folder is the one that runs
    assert "script-ran-and-failed" in app.hotel("test").stdout


def test_edit_replaces_a_test_and_keeps_every_old_version(app):
    app.write("hotel.toml", PASSING)
    _add(app, run="echo version-one; exit 1")
    edit = ["edit", "has-readme", "--suite", "rules", "--description", "Still about the README."]
    second = app.hotel(*edit, "--run", "echo version-two; exit 1", "--why", "First rewrite.")
    assert second.returncode == 0, second.stdout + second.stderr
    assert "Old version kept in suites/rules/has-readme_old" in second.stdout
    third = app.hotel(*edit, "--run", "echo version-three", "--why", "Second\nrewrite.")
    assert "Old version kept in suites/rules/has-readme_old2" in third.stdout

    rules = app.root / "suites/rules"
    assert "version-one" in (rules / "has-readme_old/test.toml").read_text()
    assert "version-two" in (rules / "has-readme_old2/test.toml").read_text()
    assert "version-three" in (rules / "has-readme/test.toml").read_text()
    done = app.hotel("test")
    assert done.returncode == 0 and "has-readme_old" not in done.stdout  # old versions never run
    last = (app.root / "suites/changes.txt").read_text().splitlines()[-1]
    assert last.endswith("edited | rules/has-readme | Second rewrite. | old version kept as has-readme_old2")


def test_edit_keeps_whatever_it_is_not_given(app):
    app.write("hotel.toml", PASSING)
    script = app.write("scratch/check.py", "print('first script')\n")
    data = app.write("scratch/data.txt", "kept\n")
    _add(app, run="{python} {test_dir}/check.py", more=["--file", str(script), "--file", str(data), "--timeout", "30"])
    test_dir = app.root / "suites/rules/has-readme"

    script.write_text("print('second script')\n")
    done = app.hotel("edit", "has-readme", "--suite", "rules", "--file", str(script), "--why", "Fix the script.")
    assert done.returncode == 0, done.stdout + done.stderr
    settings = (test_dir / "test.toml").read_text()
    assert 'run = "{python} {test_dir}/check.py"' in settings and "The app has a README." in settings
    assert "timeout = 30" in settings
    assert (test_dir / "data.txt").read_text() == "kept\n"
    assert "second script" in (test_dir / "check.py").read_text()
    assert "first script" in (app.root / "suites/rules/has-readme_old/check.py").read_text()

    done = app.hotel("edit", "has-readme", "--suite", "rules", "--remove-file", "data.txt",
                     "--description", "Runs the script.", "--why", "The data is not needed.")
    assert done.returncode == 0, done.stdout + done.stderr
    assert sorted(p.name for p in test_dir.iterdir()) == ["check.py", "test.toml"]
    assert 'description = "Runs the script."' in (test_dir / "test.toml").read_text()
    assert app.hotel("test").returncode == 0


def test_edit_refuses_when_there_is_nothing_to_change_or_to_remove(app):
    app.write("hotel.toml", PASSING)
    _add(app)
    nothing = app.hotel("edit", "has-readme", "--suite", "rules", "--why", "w")
    assert nothing.returncode == 2 and "nothing to change" in nothing.stderr
    for name in ("missing.txt", "test.toml", "../hotel.toml"):
        done = app.hotel("edit", "has-readme", "--suite", "rules", "--remove-file", name, "--why", "w")
        assert done.returncode == 2 and "has no file of that name" in done.stderr, name
    assert (app.root / "hotel.toml").is_file()
    assert not (app.root / "suites/rules/has-readme_old").exists()
    assert len((app.root / "suites/changes.txt").read_text().splitlines()) == 4  # header + the add


def test_helpers_are_shared_by_a_suites_tests_and_changed_only_by_command(app):
    app.write("hotel.toml", PASSING)
    helper = app.write("scratch/fake.py", "ANSWER = 42\n")
    uses_helper = 'PYTHONPATH={helpers_dir} {python} -c "import fake, sys; sys.exit(fake.ANSWER != 42)"'
    _add(app, name="first", run=uses_helper)
    _add(app, name="second", run='test "$HOTEL_HELPERS_DIR" = {helpers_dir} && test -f {helpers_dir}/fake.py')
    assert app.hotel("test").returncode == 1  # no helpers yet

    done = app.hotel("helpers", "--suite", "rules", "--file", str(helper), "--why", "Both tests use the fake.")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Added the helpers of suite rules in suites/rules/helpers" in done.stdout
    passing = app.hotel("test")
    assert passing.returncode == 0, passing.stdout
    assert "✓ first" in passing.stdout and "✓ second" in passing.stdout and "helpers" not in passing.stdout

    helper.write_text("ANSWER = 7\n")
    done = app.hotel("helpers", "--suite", "rules", "--file", str(helper), "--why", "Try another answer.")
    assert "Old version kept in suites/rules/helpers_old" in done.stdout
    assert "✗ first" in app.hotel("test").stdout
    record = (app.root / "suites/changes.txt").read_text().splitlines()
    assert record[-2].split(" | ")[1:] == ["added ", "rules/helpers", "Both tests use the fake."]
    assert record[-1].endswith("edited | rules/helpers | Try another answer. | old version kept as helpers_old")

    reserved = _add(app, name="helpers")
    assert reserved.returncode == 2 and "reserved" in reserved.stderr
    no_suite = app.hotel("helpers", "--suite", "nope", "--file", str(helper), "--why", "w")
    assert no_suite.returncode == 2 and "no suite named" in no_suite.stderr


def test_old_copies_are_removed_once_git_holds_them(app):
    app.write("hotel.toml", PASSING)
    assert app.git("init", "-q").returncode == 0
    _add(app, run="echo version-one")
    rules = app.root / "suites/rules"

    def edit(version):
        done = app.hotel("edit", "has-readme", "--suite", "rules", "--run", f"echo {version}", "--why", version)
        assert done.returncode == 0, done.stdout + done.stderr
        return done

    edit("version-two")
    edit("version-three")  # nothing committed yet, so both copies stay
    assert {p.name for p in rules.iterdir()} >= {"has-readme_old", "has-readme_old2"}

    app.git("add", "-A")
    assert app.git("commit", "-q", "-m", "tests").returncode == 0
    done = edit("version-four")
    assert "Removed older kept copies that git already holds: has-readme_old, has-readme_old2" in done.stdout
    assert sorted(p.name for p in rules.iterdir()) == ["has-readme", "has-readme_old", "suite.toml"]
    assert "version-three" in (rules / "has-readme_old/test.toml").read_text()
    last = (app.root / "suites/changes.txt").read_text().splitlines()[-1]
    assert last.endswith(
        "removed earlier copies has-readme_old, has-readme_old2 (git holds them); old version kept as has-readme_old"
    )


def test_edit_only_replaces_tests_that_exist_as_folders(app):
    app.write("hotel.toml", PASSING + '\n[[suite]]\nname = "rules"\n')
    app.write("suites/rules/suite.toml", '[[check]]\nname = "by-hand"\nrun = "true"\n')
    options = ["--suite", "rules", "--run", "true", "--description", "d", "--why", "w"]
    missing = app.hotel("edit", "nope", *options)
    assert missing.returncode == 2 and "hotel add" in missing.stderr
    by_hand = app.hotel("edit", "by-hand", *options)
    assert by_hand.returncode == 2 and "written by hand" in by_hand.stderr
    assert not (app.root / "suites/changes.txt").exists()


def test_a_bad_file_leaves_the_existing_test_untouched(app):
    app.write("hotel.toml", PASSING)
    _add(app)
    done = app.hotel("edit", "has-readme", "--suite", "rules", "--run", "true",
                     "--description", "d", "--why", "w", "--file", "does-not-exist.py")
    assert done.returncode == 2 and "no such file" in done.stderr
    assert sorted(p.name for p in (app.root / "suites/rules").iterdir()) == ["has-readme", "suite.toml"]


def test_shared_tests_go_to_hotels_folder_and_app_tests_stay_in_the_app(app, tmp_path):
    shared = tmp_path / "shared-suites"
    shared.mkdir()
    env = {"HOTEL_SUITES_PATH": str(shared)}
    app.write("hotel.toml", PASSING)
    done = _add(app, suite="general", more=["--shared"], env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (shared / "general/has-readme/test.toml").is_file()
    assert "added  | general/has-readme" in (shared / "changes.txt").read_text()
    assert not (app.root / "suites").exists()
    assert "✗ has-readme" in app.hotel("test", env=env).stdout  # listed in hotel.toml, so it runs

    in_app = _add(app, name="app-only", suite="general", env=env)
    assert in_app.returncode == 2 and "--shared" in in_app.stderr  # would hide the shared suite
    edited = app.hotel("edit", "has-readme", "--suite", "general", "--run", "true",
                       "--description", "d", "--why", "w", env=env)
    assert edited.returncode == 0 and (shared / "general/has-readme_old").is_dir()


def test_there_is_no_command_that_removes_a_test(app):
    app.write("hotel.toml", PASSING)
    for word in ("remove", "delete", "rm"):
        done = app.hotel(word, "has-readme", "--suite", "rules")
        assert done.returncode == 2 and "invalid choice" in done.stderr


# --- adapters -----------------------------------------------------------------------------

def _stop_event(app, session="s1") -> str:
    return json.dumps({"session_id": session, "cwd": str(app.root), "hook_event_name": "Stop"})


def test_claude_hook_does_nothing_outside_hotel_apps(app):
    done = app.hotel("hook", "claude", stdin=_stop_event(app))
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_claude_hook_lets_claude_stop_when_checks_pass(app):
    app.write("hotel.toml", PASSING)
    done = app.hotel("hook", "claude", stdin=_stop_event(app))
    assert done.returncode == 0
    assert "PASSED" in json.loads(done.stdout)["systemMessage"]
    again = app.hotel("hook", "claude", stdin=_stop_event(app))
    assert (again.returncode, again.stdout) == (0, "")  # nothing changed, so nothing ran


def test_claude_hook_blocks_then_gives_up_after_max_attempts(app):
    app.write("hotel.toml", "[hotel]\nmax_attempts = 2\n" + FAILING)
    for attempt in (1, 2):
        done = app.hotel("hook", "claude", stdin=_stop_event(app))
        assert done.returncode == 2, "exit 2 is what tells Claude Code to keep working"
        assert f"fix attempt {attempt} of 2" in done.stderr
        assert "the-reason-it-broke" in done.stderr
    released = app.hotel("hook", "claude", stdin=_stop_event(app))
    assert released.returncode == 0
    assert "still failing after 2 fix attempts" in json.loads(released.stdout)["systemMessage"]


def test_claude_hook_attempts_reset_once_checks_pass(app):
    app.write("hotel.toml", "[hotel]\nmax_attempts = 2\n" + FAILING)
    assert app.hotel("hook", "claude", stdin=_stop_event(app)).returncode == 2
    app.write("hotel.toml", "[hotel]\nmax_attempts = 2\n" + PASSING)
    assert app.hotel("hook", "claude", stdin=_stop_event(app)).returncode == 0
    app.write("hotel.toml", "[hotel]\nmax_attempts = 2\n" + FAILING)
    done = app.hotel("hook", "claude", stdin=_stop_event(app))
    assert "fix attempt 1 of 2" in done.stderr


def test_claude_hook_in_report_mode_never_blocks(app):
    app.write("hotel.toml", '[hotel]\non_fail = "report"\n' + FAILING)
    done = app.hotel("hook", "claude", stdin=_stop_event(app))
    assert done.returncode == 0
    message = json.loads(done.stdout)["systemMessage"]
    assert "FAILED" in message and "the-reason-it-broke" in message


def test_claude_hook_reports_a_broken_manifest(app):
    app.write("hotel.toml", '[[suite]]\nname = "ghost"\n')
    done = app.hotel("hook", "claude", stdin=_stop_event(app))
    assert done.returncode == 2
    assert "no suite named 'ghost'" in done.stderr


def test_git_hook_stops_a_commit_until_checks_pass(app):
    app.write("hotel.toml", FAILING)
    assert app.git("init", "-q").returncode == 0
    installed = app.hotel("install", "git")
    assert installed.returncode == 0, installed.stderr
    assert "pre-commit hook installed" in installed.stdout

    app.git("add", "-A")
    blocked = app.git("commit", "-q", "-m", "first")
    assert blocked.returncode != 0
    assert "the-reason-it-broke" in blocked.stderr
    assert app.git("rev-parse", "HEAD").returncode != 0, "the commit must not exist"

    app.write("hotel.toml", PASSING)
    app.git("add", "-A")
    allowed = app.git("commit", "-q", "-m", "first")
    assert allowed.returncode == 0, allowed.stderr
    assert app.git("rev-parse", "HEAD").returncode == 0


def test_git_hook_in_report_mode_lets_the_commit_through(app):
    app.write("hotel.toml", '[hotel]\non_fail = "report"\n' + FAILING)
    app.git("init", "-q")
    app.hotel("install", "git")
    app.git("add", "-A")
    done = app.git("commit", "-q", "-m", "first")
    assert done.returncode == 0, done.stderr
    assert "FAILED" in done.stderr


def test_git_install_leaves_someone_elses_hook_alone(app):
    app.write("hotel.toml", PASSING)
    app.git("init", "-q")
    theirs = app.write(".git/hooks/pre-commit", "#!/bin/sh\necho theirs\n")
    done = app.hotel("install", "git")
    assert "left alone" in done.stdout
    assert theirs.read_text() == "#!/bin/sh\necho theirs\n"


def test_install_claude_and_agents_write_project_files(app):
    app.write("hotel.toml", PASSING)
    done = app.hotel("install", "claude", "agents")
    assert done.returncode == 0, done.stderr
    settings = json.loads((app.root / ".claude/settings.json").read_text())
    assert settings["hooks"]["Stop"][0]["hooks"][0]["command"] == "hotel hook claude"
    assert "hotel test" in (app.root / "AGENTS.md").read_text()
