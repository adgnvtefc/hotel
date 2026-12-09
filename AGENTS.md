<!-- hotel:start -->
## Testing with hotel

This project uses `hotel` to run its test suites. `hotel.toml` lists them.

- Every time you finish a set of edits, run `hotel test`. It runs the fast suites and exits non-zero if any check fails.
- If it fails, read the output (full logs are in `.hotel/logs/`), fix the cause in the code, and run it again. Do not weaken or delete checks to get a pass, and do not report the work as finished while it fails.
- Before a commit or pull request, and after changes that affect how the app behaves end to end, run `hotel test --full`.
- `hotel list` shows the suites and their tests, `hotel test NAME` runs one suite, and `--json` gives machine-readable results.

### Changing tests

Tests live in `suites/` folders and are changed only through hotel's commands. Do not create, change, move or delete files under `suites/` by hand.

- Add a test: `hotel add NAME --suite SUITE --run "COMMAND" --description "what it proves" --why "reason for adding it"`. Add `--file PATH` for each file the test needs (use `{test_dir}` in the command to refer to them), and `--shared` if the test is general enough to be useful to any app.
- Replace a test: `hotel edit NAME --suite SUITE ...` with the same options, giving the whole new test. The old version is kept as `NAME_old`.
- There is no command to remove a test. If one should go, tell the user and leave it in place.
- Every add and edit is recorded in `suites/changes.txt`. Say in your final message which tests you added or replaced.
<!-- hotel:end -->
