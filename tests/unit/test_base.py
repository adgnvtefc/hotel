"""What a change is compared with, how big it is, and the app as it was at that commit."""

from hotel import base

ONE_CHECK = """
    [[suite]]
    name = "quick"
    [[suite.check]]
    name = "ok"
    run = "true"
"""


def repo(app, text="one\ntwo\n"):
    """A repository on `main` with one commit holding notes.txt."""
    app.git("init", "-q", "-b", "main")
    app.write("notes.txt", text)
    app.git("add", "-A")
    app.git("commit", "-q", "-m", "first")
    return app.git("rev-parse", "HEAD").stdout.strip()


class TestFind:
    def test_a_folder_that_is_not_a_repository_has_nothing_to_compare_with(self, app):
        app.write("notes.txt", "one\n")
        assert base.find(app.root) is None

    def test_a_clean_repository_with_nothing_unpushed_has_nothing_to_compare_with(self, app):
        repo(app)
        assert base.find(app.root) is None

    def test_uncommitted_work_is_compared_with_the_last_commit(self, app):
        first = repo(app)
        app.write("notes.txt", "one\ntwo\nthree\n")
        found = base.find(app.root)
        assert (found.commit, found.name) == (first, "the last commit")

    def test_a_new_file_alone_counts_as_uncommitted_work(self, app):
        first = repo(app)
        app.write("more.txt", "x\n")
        assert base.find(app.root).commit == first

    def test_a_branch_is_compared_with_where_it_left_main(self, app):
        first = repo(app)
        app.git("checkout", "-q", "-b", "work")
        app.write("notes.txt", "changed\n")
        app.git("commit", "-q", "-am", "second")
        app.write("notes.txt", "changed again\n")  # uncommitted work on top: still compared with main
        found = base.find(app.root)
        assert (found.commit, found.name) == (first, "main")

    def test_a_branch_with_no_commits_of_its_own_falls_back_to_the_last_commit(self, app):
        first = repo(app)
        app.git("checkout", "-q", "-b", "work")
        assert base.find(app.root) is None
        app.write("notes.txt", "changed\n")
        assert base.find(app.root).name == "the last commit"
        assert base.find(app.root).commit == first

    def test_unpushed_commits_on_main_are_compared_with_what_the_remote_has(self, app, tmp_path):
        first = repo(app)
        app.git("init", "-q", "--bare", str(tmp_path / "remote.git"))
        app.git("remote", "add", "origin", str(tmp_path / "remote.git"))
        app.git("push", "-q", "-u", "origin", "main")
        assert base.find(app.root) is None
        app.write("notes.txt", "changed\n")
        app.git("commit", "-q", "-am", "second")
        found = base.find(app.root)
        assert (found.commit, found.name) == (first, "origin/main")


class TestSize:
    def test_counts_changed_lines_new_files_and_files_that_are_not_text(self, app):
        first = repo(app)
        app.write("notes.txt", "one\nTWO\nthree\n")          # one line changed, one added
        app.write("new.txt", "a\nb\nc\n")                    # a new file git doesn't know yet
        (app.root / "picture.bin").write_bytes(b"\0\1\2\n\n")  # not text: a file, but no lines
        found = base.size(app.root, base.Base(first, "main"))
        assert (found.files, found.added, found.removed) == (3, 5, 1)
        assert not found.large

    def test_committed_and_uncommitted_work_are_counted_together(self, app):
        first = repo(app)
        app.write("notes.txt", "one\ntwo\nthree\n")
        app.git("commit", "-q", "-am", "second")
        app.write("notes.txt", "one\ntwo\nthree\nfour\n")
        found = base.size(app.root, base.Base(first, "main"))
        assert (found.files, found.added, found.removed) == (1, 2, 0)

    def test_files_git_ignores_are_not_counted(self, app):
        first = repo(app)
        app.write(".gitignore", "data/\n")
        app.write("data/big.txt", "x\n" * 5000)
        found = base.size(app.root, base.Base(first, "main"))
        assert (found.files, found.added) == (1, 1)

    def test_a_change_past_the_limit_is_large(self, app):
        first = repo(app)
        app.write("long.txt", "x\n" * (base.LARGE + 1))
        assert base.size(app.root, base.Base(first, "main")).large

    def test_outside_a_repository_there_is_no_size(self, app):
        assert base.size(app.root, base.Base("abc", "main")) is None


class TestCheckout:
    def test_gives_the_app_as_it_was_and_cleans_up(self, app):
        first = repo(app)
        app.write("notes.txt", "changed\n")
        app.write("untracked.txt", "x\n")
        with base.checkout(app.root, base.Base(first, "main")) as copy:
            assert copy.name == app.root.name
            assert (copy / "notes.txt").read_text() == "one\ntwo\n"
            assert not (copy / "untracked.txt").exists()
        assert not copy.exists()
        assert app.git("worktree", "list").stdout.count("\n") == 1   # only the app's own folder
        assert (app.root / "notes.txt").read_text() == "changed\n"   # the real folder is untouched

    def test_an_app_in_a_subfolder_of_its_repository_gets_the_same_subfolder(self, app):
        app.write("server/notes.txt", "one\n")
        first = repo(app)
        with base.checkout(app.root / "server", base.Base(first, "main")) as copy:
            assert (copy / "notes.txt").read_text() == "one\n"

    def test_a_commit_that_does_not_exist_gives_nothing(self, app):
        repo(app)
        with base.checkout(app.root, base.Base("0" * 40, "main")) as copy:
            assert copy is None

    def test_outside_a_repository_gives_nothing(self, app):
        with base.checkout(app.root, base.Base("0" * 40, "main")) as copy:
            assert copy is None


class TestRemembered:
    def test_results_are_kept_for_the_same_commit_and_dropped_for_another(self, app):
        first = repo(app)
        here = base.Base(first, "main")
        assert base.remembered(app.root, here) == {}
        base.remember(app.root, here, {"quick/ok": {"ok": False, "tail": "boom"}})
        assert base.remembered(app.root, here) == {"quick/ok": {"ok": False, "tail": "boom"}}
        assert base.remembered(app.root, base.Base("f" * 40, "main")) == {}
        assert not app.git("status", "--porcelain").stdout   # kept in git's own folder, not the app's

    def test_outside_a_repository_nothing_is_kept_and_nothing_breaks(self, app):
        nowhere = base.Base("0" * 40, "main")
        base.remember(app.root, nowhere, {"a": {"ok": True, "tail": ""}})
        assert base.remembered(app.root, nowhere) == {}
