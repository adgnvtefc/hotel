<!-- hotel:start -->
## Testing with hotel

This project uses `hotel` to run its test suites. `hotel.toml` lists them.

- Every time you finish a set of edits, run `hotel test`. It runs the fast suites and exits non-zero if any check fails.
- If it fails, read the output (full logs are in `.hotel/logs/`), fix the cause in the code, and run it again. Do not weaken or delete checks to get a pass, and do not report the work as finished while it fails.
- Before a commit or pull request, and after changes that affect how the app behaves end to end, run `hotel test --full`.
- `hotel list` shows the suites and their tests, `hotel test NAME` runs one suite, and `--json` gives machine-readable results.
- When a run fails, hotel says for each failed check whether the failure is new. "new: it passed on main" means your change broke it. "was already failing on main" means it failed before you started: it is still a failure, so say in your final message that it was failing before your change, and do not describe the work as passing. "not known" means hotel has never run on the commit your change started from, which the line names: do not guess. If the main folder holds that commit, run `hotel test` there and run yours again.
- `hotel.toml` may list `live_ports`: the app's real, running services. A test may not connect to one, and a check whose test does fails even if the test passed. Give the test a stand-in. Do not take a port off the list to get a pass.
- A test that needs the real thing (a real model, a real service) goes in a suite in the `live` tier. Only `hotel test --live` runs those. When the answer can vary from run to run, as a model's does, add the test with `--times N` (and `--need M` if not every run has to pass). When you check something by hand against the real thing and the result matters, add it as a live test: a script you delete proves nothing later.

### Before calling the work done

- hotel ends a run with how big the change is. When it says "large change", or when the work changes more than one project, have a reviewer that did not write the code read the whole change before it is merged, and fix what it finds. Passing tests do not replace this.
- When a README or a design makes a promise ("the location is removed", "nothing is saved in the log"), there must be a test whose input would break the promise and which checks that it did not. A test that only shows the feature running is not that test.

### Changing tests

Tests live in `suites/` folders and are changed only through hotel's commands. Do not create, change, move or delete files under `suites/` by hand.

- Add a test: `hotel add NAME --suite SUITE --run "COMMAND" --description "what it proves" --why "reason for adding it"`. Add `--file PATH` for each file the test needs (use `{test_dir}` in the command to refer to them), and `--shared` if the test is general enough to be useful to any app.
- Change a test: `hotel edit NAME --suite SUITE --why "reason"` with only what changes: `--run`, `--description`, `--timeout`, `--file PATH` (adds or replaces that file) or `--remove-file NAME`. Everything else is kept. The old version is kept as `NAME_old`.
- Files that several tests in a suite share go in the suite's helpers folder, not copied into each test: `hotel helpers --suite SUITE --file PATH --why "reason"` (or `--remove-file NAME`). A test's command finds them at `{helpers_dir}`.
- There is no command to remove a test. If one should go, tell the user and leave it in place.
- Every add, edit and helpers change is recorded in `suites/changes.txt`. Say in your final message which tests and helpers you added or changed.
<!-- hotel:end -->
