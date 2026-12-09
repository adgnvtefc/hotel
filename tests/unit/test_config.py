import pytest

from hotel.config import ConfigError, find_app_root, load_app
from hotel.runner import select_suites


def test_inline_suite_loads_with_defaults(app):
    app.write("hotel.toml", """
        [[suite]]
        name = "unit"
        [[suite.check]]
        name = "tests"
        run = "true"
    """)
    loaded = load_app(app.root)
    suite = loaded.suites[0]
    assert (suite.name, suite.tier, suite.source) == ("unit", "fast", "inline")
    assert suite.checks[0].run == "true"
    assert loaded.settings.on_fail == "block"
    assert loaded.settings.max_attempts == 3


def test_shared_suite_is_found_by_name(app):
    app.write("hotel.toml", '[[suite]]\nname = "python-tests"\n')
    suite = load_app(app.root).suites[0]
    assert suite.source == "builtin"
    assert suite.dir.name == "python-tests"


def test_app_suite_wins_over_shared_suite_of_same_name(app):
    app.write("hotel.toml", '[[suite]]\nname = "python-tests"\n')
    app.write("suites/python-tests/suite.toml", '[[check]]\nname = "mine"\nrun = "true"\n')
    suite = load_app(app.root).suites[0]
    assert suite.source == "app"
    assert suite.checks[0].name == "mine"


def test_manifest_overrides_tier_and_merges_env(app):
    app.write("hotel.toml", """
        [[suite]]
        name = "smoke"
        use = "local"
        tier = "full"
        env = { B = "from-manifest", C = "3" }
    """)
    app.write("suites/local/suite.toml", """
        tier = "fast"
        env = { A = "1", B = "from-suite" }
        [[check]]
        name = "c"
        run = "true"
    """)
    suite = load_app(app.root).suites[0]
    assert suite.name == "smoke"
    assert suite.tier == "full"
    assert suite.env == {"A": "1", "B": "from-manifest", "C": "3"}


def test_unknown_suite_error_names_the_shared_suites(app):
    app.write("hotel.toml", '[[suite]]\nname = "nope"\n')
    with pytest.raises(ConfigError) as error:
        load_app(app.root)
    assert "no suite named 'nope'" in str(error.value)
    assert "python-tests" in str(error.value)


@pytest.mark.parametrize("manifest, expected", [
    ('[[suite]]\nname = "a"\ntier = "slow"\n[[suite.check]]\nname = "c"\nrun = "true"\n', "tier must be one of"),
    ('[[suite]]\nname = "a"\n[[suite.check]]\nname = "c"\n', "needs a `name` and a `run`"),
    ('[[suite]]\ntier = "fast"\n', "needs a name"),
    ('[hotel]\non_fail = "explode"\n', "on_fail must be one of"),
    ('[[suite]]\nname = "a"\ntypo = 1\n[[suite.check]]\nname = "c"\nrun = "true"\n', "unknown setting"),
    ('[[suite]]\nname = "a"\n[suite.service]\nstart = "x"\n[[suite.check]]\nname = "c"\nrun = "true"\n', "ready_url"),
    ("this is not toml", "not valid TOML"),
])
def test_invalid_manifests_are_rejected_with_a_reason(app, manifest, expected):
    app.write("hotel.toml", manifest)
    with pytest.raises(ConfigError) as error:
        load_app(app.root)
    assert expected in str(error.value)


def test_duplicate_suite_names_are_rejected(app):
    entry = '[[suite]]\nname = "a"\n[[suite.check]]\nname = "c"\nrun = "true"\n'
    app.write("hotel.toml", entry + entry)
    with pytest.raises(ConfigError, match="listed twice"):
        load_app(app.root)


def test_app_root_is_found_from_a_subfolder(app):
    app.write("hotel.toml", "")
    deep = app.root / "src" / "pkg"
    deep.mkdir(parents=True)
    assert find_app_root(deep) == app.root.resolve()


def test_tier_selection(app):
    app.write("hotel.toml", """
        [[suite]]
        name = "quick"
        tier = "fast"
        [[suite.check]]
        name = "c"
        run = "true"

        [[suite]]
        name = "slow"
        tier = "full"
        [[suite.check]]
        name = "c"
        run = "true"
    """)
    loaded = load_app(app.root)
    assert [s.name for s in select_suites(loaded, [], "fast")] == ["quick"]
    assert [s.name for s in select_suites(loaded, [], "full")] == ["quick", "slow"]
    assert [s.name for s in select_suites(loaded, ["slow"], "fast")] == ["slow"]
    with pytest.raises(ConfigError, match="no suite named ghost"):
        select_suites(loaded, ["ghost"], "fast")


def test_suite_tests_are_folders_and_old_versions_never_run(app):
    app.write("hotel.toml", '[[suite]]\nname = "rules"\n')
    app.write("suites/rules/suite.toml", 'tier = "fast"\n')
    app.write("suites/rules/b-second/test.toml", 'description = "B"\nrun = "true"\n')
    app.write("suites/rules/a-first/test.toml", 'description = "A"\nrun = "true"\ntimeout = 5\n')
    app.write("suites/rules/a-first_old/test.toml", 'description = "gone"\nrun = "false"\n')
    app.write("suites/rules/a-first_old2/test.toml", 'description = "gone"\nrun = "false"\n')
    app.write("suites/rules/notes/readme.txt", "a folder without test.toml is not a test\n")
    checks = load_app(app.root).suites[0].checks
    assert [check.name for check in checks] == ["a-first", "b-second"]
    assert checks[0].description == "A" and checks[0].timeout == 5
    assert checks[0].dir == app.root / "suites/rules/a-first"


def test_handwritten_check_and_test_folder_cannot_share_a_name(app):
    app.write("hotel.toml", '[[suite]]\nname = "rules"\n')
    app.write("suites/rules/suite.toml", '[[check]]\nname = "same"\nrun = "true"\n')
    app.write("suites/rules/same/test.toml", 'run = "true"\n')
    with pytest.raises(ConfigError) as error:
        load_app(app.root)
    assert "more than one test is named same" in str(error.value)


def test_suite_with_no_tests_is_rejected(app):
    app.write("hotel.toml", '[[suite]]\nname = "rules"\n')
    app.write("suites/rules/suite.toml", 'tier = "fast"\n')
    with pytest.raises(ConfigError) as error:
        load_app(app.root)
    assert "has no tests" in str(error.value)
