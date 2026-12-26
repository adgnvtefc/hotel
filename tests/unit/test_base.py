"""What a change is compared with, how big it is, and the app as it was at that commit."""

import os

import pytest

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


    def test_a_tag_that_is_also_called_main_does_not_hide_which_branch_this_is(self, app):
        repo(app)
        app.git("branch", "master")
        app.write("notes.txt", "more\n")
        app.git("commit", "-q", "-am", "second")
        app.git("tag", "main")
        app.write("notes.txt", "edited\n")
        assert base.find(app.root).name == "the last commit"

    def test_on_main_a_leftover_master_branch_is_not_where_the_work_started(self, app):
        repo(app)
        app.git("branch", "master")                 # the old name, kept after a rename, now behind
        app.write("notes.txt", "more\n")
        app.git("commit", "-q", "-am", "second")
        second = app.git("rev-parse", "HEAD").stdout.strip()
        assert base.find(app.root) is None
        app.write("notes.txt", "edited\n")
        found = base.find(app.root)
        assert (found.commit, found.name) == (second, "the last commit")

    def test_a_branch_is_compared_with_the_start_it_left_most_recently(self, app, tmp_path):
        repo(app)
        app.git("init", "-q", "--bare", str(tmp_path / "remote.git"))
        app.git("remote", "add", "origin", str(tmp_path / "remote.git"))
        app.git("push", "-q", "-u", "origin", "main")
        app.write("notes.txt", "someone else's work\n")
        app.git("commit", "-q", "-am", "theirs")
        app.git("push", "-q", "origin", "main")
        theirs = app.git("rev-parse", "HEAD").stdout.strip()
        app.git("checkout", "-q", "-b", "work")
        app.git("branch", "-f", "main", "HEAD~1")    # this machine's main is behind the remote's
        app.write("notes.txt", "mine\n")
        app.git("commit", "-q", "-am", "mine")
        found = base.find(app.root)
        assert (found.commit, found.name) == (theirs, "origin/main")   # their commit is not counted as mine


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

    def test_a_zero_byte_far_into_a_text_file_does_not_make_it_count_for_nothing(self, app):
        first = repo(app)
        (app.root / "log.txt").write_bytes(b"line\n" * 5000 + b"\0" + b"line\n" * 10)
        (app.root / "image.bin").write_bytes(b"\0\1\2" + b"line\n" * 10)
        assert base.size(app.root, base.Base(first, "main")).added == 5010   # as git counts it; the image adds none

    def test_a_last_line_with_no_line_break_counts_and_a_link_adds_nothing(self, app, tmp_path):
        first = repo(app)
        (app.root / "short.txt").write_text("one line, no line break")
        (tmp_path / "big.txt").write_text("x\n" * 5000)
        os.symlink(tmp_path / "big.txt", app.root / "link.txt")
        found = base.size(app.root, base.Base(first, "main"))
        assert (found.files, found.added) == (2, 1)

    def test_outside_a_repository_there_is_no_size(self, app):
        assert base.size(app.root, base.Base("abc", "main")) is None


class TestTree:
    """git's id for the code as it stands: what results are filed under."""

    def test_a_clean_folder_has_its_commits_own_id(self, app):
        first = repo(app)
        assert base.tree(app.root) == base.tree_of(app.root, base.Base(first, "main"))

    def test_any_change_or_new_file_gives_another_id_and_undoing_it_gives_the_first_back(self, app):
        first = repo(app)
        clean = base.tree(app.root)
        app.write("notes.txt", "changed\n")
        changed = base.tree(app.root)
        app.write("notes.txt", "one\ntwo\n")
        app.write("new.txt", "x\n")
        added = base.tree(app.root)
        (app.root / "new.txt").unlink()
        assert len({clean, changed, added}) == 3   # three states, three ids
        assert base.tree(app.root) == clean == base.tree_of(app.root, base.Base(first, "main"))

    def test_files_git_ignores_do_not_change_the_id(self, app):
        app.write(".gitignore", "build/\n")
        repo(app)
        clean = base.tree(app.root)
        app.write("build/output.txt", "x\n")
        assert base.tree(app.root) == clean

    def test_work_that_was_tested_and_then_committed_keeps_its_id(self, app):
        repo(app)
        app.write("notes.txt", "changed\n")
        app.write("new.txt", "x\n")
        before = base.tree(app.root)
        app.git("add", "-A")
        app.git("commit", "-q", "-m", "second")
        head = app.git("rev-parse", "HEAD").stdout.strip()
        assert before == base.tree_of(app.root, base.Base(head, "main"))

    def test_working_it_out_changes_nothing_in_the_folder_or_in_what_is_staged(self, app):
        repo(app)
        app.write("notes.txt", "staged\n")
        app.git("add", "notes.txt")
        app.write("notes.txt", "staged\nand not staged\n")
        app.write("new.txt", "x\n")
        before = (app.git("status", "--porcelain").stdout, app.git("diff", "--cached").stdout, app.git("diff").stdout)
        assert base.tree(app.root)
        assert (app.git("status", "--porcelain").stdout, app.git("diff", "--cached").stdout, app.git("diff").stdout) == before

    def test_a_linked_worktree_and_a_repository_with_no_commit_both_work(self, app, tmp_path):
        app.git("init", "-q", "-b", "main")
        app.write("notes.txt", "one\n")
        assert base.tree(app.root)                      # nothing committed or staged yet
        app.git("add", "-A")
        app.git("commit", "-q", "-m", "first")
        app.git("worktree", "add", "-q", "-b", "work", str(tmp_path / "linked"))
        assert base.tree(tmp_path / "linked") == base.tree(app.root)

    def test_outside_a_repository_there_is_no_id(self, app):
        assert base.tree(app.root) is None

    def test_a_split_list_of_staged_files_leaves_nothing_more_in_the_repository(self, app):
        repo(app)
        app.git("config", "core.splitIndex", "true")
        app.git("update-index", "--split-index")
        before = sorted(path.name for path in (app.root / ".git").iterdir())
        clean = base.tree(app.root)
        for change in ("two\n", "three\n", "four\n", "five\n"):
            app.write("notes.txt", change)
            app.write(f"new-{change.strip()}.txt", change)
            assert base.tree(app.root) != clean
        assert sorted(path.name for path in (app.root / ".git").iterdir()) == before

    def test_too_many_bytes_of_new_files_and_there_is_no_id(self, app, monkeypatch):
        repo(app)
        app.write("new.bin", "x" * 5000)
        assert base.tree(app.root)
        monkeypatch.setattr(base, "MOST_NEW", 4000)
        assert base.tree(app.root) is None

    def test_a_sparse_checkout_has_no_id(self, app):
        app.write("kept/a.txt", "a\n")
        app.write("left-out/b.txt", "b\n")
        repo(app)
        app.git("sparse-checkout", "set", "kept")
        assert not (app.root / "left-out").exists() and base.tree(app.root) is None


class TestRecorded:
    def test_results_are_found_under_the_id_they_were_filed_under_and_no_other(self, app):
        repo(app)
        base.record(app.root, "aaa", {"k": {"ok": False, "output": "x"}})
        found = base.recorded(app.root, "aaa")
        assert found["k"] == {"ok": False, "output": "x"} and found["at"]
        assert base.recorded(app.root, "bbb") == {} and base.recorded(app.root, None) == {}
        assert not app.git("status", "--porcelain").stdout   # kept in git's own folder, not the app's

    def test_a_later_run_of_other_checks_adds_to_what_is_there(self, app):
        repo(app)
        base.record(app.root, "aaa", {"one": {"ok": True, "output": ""}})
        base.record(app.root, "aaa", {"two": {"ok": False, "output": "x"}, "one": {"ok": False, "output": "y"}})
        found = base.recorded(app.root, "aaa")
        assert (found["one"]["ok"], found["two"]["ok"]) == (False, False)

    def test_when_full_the_least_recently_used_goes_and_being_looked_up_counts_as_use(self, app, monkeypatch):
        repo(app)
        monkeypatch.setattr(base, "KEPT", 2)
        clock = iter(f"2026-01-01 00:00:{second:02d}" for second in range(60))
        monkeypatch.setattr(base, "_now", lambda: next(clock))
        base.record(app.root, "main", {"k": {"ok": True, "output": ""}})
        base.record(app.root, "bbb", {"k": {"ok": True, "output": ""}})
        assert base.recorded(app.root, "main")["at"] == "2026-01-01 00:00"   # read: the one branches are compared with
        base.record(app.root, "ccc", {"k": {"ok": True, "output": ""}})
        assert base.recorded(app.root, "bbb") == {}                           # the one nobody asked about went
        assert base.recorded(app.root, "main") and base.recorded(app.root, "ccc")

    def test_many_runs_filing_at_once_lose_nothing_and_leave_no_scratch_files(self, app):
        import subprocess
        import sys
        repo(app)
        code = "import sys; from pathlib import Path; from hotel import base; base.record(Path('.'), sys.argv[1], {'k': {'ok': True, 'output': ''}})"
        runs = [subprocess.Popen([sys.executable, "-c", code, f"id{n}"], cwd=app.root) for n in range(24)]
        assert [run.wait(timeout=60) for run in runs] == [0] * 24
        assert all(base.recorded(app.root, f"id{n}") for n in range(24))
        assert sorted(path.name for path in (app.root / ".git").glob("hotel-results*")) == ["hotel-results.json", "hotel-results.json.lock"]

    @pytest.mark.parametrize("damaged", [
        "not json", "[]", '{"aaa": []}', '{"aaa": {"at": "x", "checks": []}}', '{"aaa": {"checks": {}}}',
        '{"aaa": {"at": "x", "checks": {"k": "x"}}}', '{"aaa": {"at": "x", "checks": {"k": {"ok": true}}}}',
        '{"aaa": {"at": "x", "checks": {"k": {"ok": "yes", "output": ""}}}}',
    ])
    def test_a_damaged_file_is_read_as_nothing_remembered(self, app, damaged):
        repo(app)
        (app.root / ".git" / base.RESULTS).write_text(damaged)
        assert "k" not in base.recorded(app.root, "aaa")
        base.record(app.root, "bbb", {"k": {"ok": True, "output": ""}})   # and it can be written again
        assert base.recorded(app.root, "bbb")["k"]["ok"] is True

    def test_two_apps_in_one_repository_file_under_different_names(self, app):
        app.write("a/x.txt", "x\n")
        app.write("b/x.txt", "x\n")
        repo(app)
        assert base.key(app.root / "a", "unit", "works") != base.key(app.root / "b", "unit", "works")
        assert base.key(app.root / "a", "unit", "works") == base.key(app.root / "a", "unit", "works")

    def test_outside_a_repository_nothing_is_kept_and_nothing_breaks(self, app):
        base.record(app.root, "aaa", {"k": {"ok": True, "output": ""}})
        assert base.recorded(app.root, "aaa") == {} and base.key(app.root, "s", "c") is None
