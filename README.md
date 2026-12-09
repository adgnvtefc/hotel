# hotel

A test runner that hosts **suites** of tests for any application. An app says which
suites it wants, and `hotel test` runs them and reports pass or fail.

hotel does not replace pytest, ruff, Playwright or any other test tool. It is the layer
above them: one command, one result format, and one place to decide what runs when.

The plan is three levels, run in this order:

| Level | What it is | Status |
|---|---|---|
| 1. Lint | A tool reads the code and flags unclean patterns. | `python-lint` suite, below |
| 2. Full-app tests | The app is started and used by a script. | not built yet |
| 3. LLM tests | A model reads the code for consistency and readability. Reported only; never fails a run. | not built yet |

## Vocabulary

| Term | Meaning |
|---|---|
| **Test** | One command that passes (exit code 0) or fails. Example: `pytest -q`. Also called a check. |
| **Suite** | A named group of tests with one purpose. Example: `python-lint`. |
| **Manifest** | `hotel.toml` in an app's root folder. Lists the suites that app runs. |
| **Tier** | How often a suite runs. `fast` runs every time edits are finished; `full` also runs slow suites. |
| **Service** | A process a suite needs while it runs, usually the app itself. hotel starts it, waits until it answers, and stops it afterwards. This is what makes end-to-end suites possible. |
| **Adapter** | The glue that makes hotel run automatically for one tool (Claude Code, git, other AI agents). |

## Install

```bash
uv tool install --editable /path/to/hotel
```

`hotel` is then available in every folder. Because the install is editable, changes to
this repo (including new shared suites) take effect immediately.

## Use it in an app

```bash
cd my-app
hotel init                        # writes hotel.toml, picking suites that fit the project
hotel test                        # run the fast tier
hotel test --full                 # run everything, including end-to-end suites
hotel test smoke                  # run one suite by name
hotel list                        # what this app runs, and which shared suites exist
hotel new checkout-flow           # create a suite that lives in this app
hotel add / hotel edit            # add a test, or replace one (see "Changing tests")
hotel install claude git agents   # make it run automatically (see below)
```

Exit codes: `0` everything passed, `1` something failed, `2` hotel could not run
(missing or invalid `hotel.toml`). Add `--json` for machine-readable results. Full output
of every check is kept in `.hotel/logs/`.

## Where suites live

A `[[suite]]` entry in `hotel.toml` is resolved in this order:

1. **In the manifest itself**, when the entry has its own `[[suite.check]]` commands.
2. **In the app**, at `suites/<name>/suite.toml`. App-specific tests belong here, next to the code they test.
3. **Shared**, in this repo's [`suites/`](suites/) folder. Reusable across apps.

```toml
[hotel]
on_fail = "block"      # "block": stop the agent / commit until fixed. "report": show failures only.
max_attempts = 3       # how many times in a row an AI agent is sent back to fix before it may stop

[[suite]]
name = "python-lint"   # shared suite
tier = "fast"

[[suite]]
name = "unit"          # defined right here
tier = "fast"
[[suite.check]]
name = "pytest"
run = "{app_python} -m pytest -q"

[[suite]]
name = "smoke"         # end-to-end: start the app, test it, stop it
use = "http-smoke"     # shared suite, given a different name here
tier = "full"
env = { HOTEL_SMOKE_URLS = "http://localhost:3000/" }
[suite.service]
start = "npm run dev"
ready_url = "http://localhost:3000/"
```

Placeholders in commands: `{app}` the app root, `{suite_dir}` the suite's folder,
`{test_dir}` the test's own folder, `{app_python}` the app's own Python, `{python}` hotel's
Python. Tests also receive `HOTEL_APP_ROOT`, `HOTEL_SUITE`, `HOTEL_SUITE_DIR`,
`HOTEL_TEST_DIR` and `HOTEL_TIER` as environment variables.

A suite folder holds its tests in two ways. Both run:

```
suites/python-lint/
  suite.toml               the suite: description, tier, optional [[check]] blocks written by hand
  ruff.toml                any file the suite's tests share
  no-magic-numbers/        one test = one folder
    test.toml              description, run command, optional timeout
  no-magic-numbers_old/    previous version kept by `hotel edit`; never runs
```

### Shared suites

| Suite | Tier | What it proves |
|---|---|---|
| `python-lint` | fast | Level 1. The Python code is clean (seven tests, listed below). |
| `python-tests` | fast | The app's pytest tests pass. |
| `node-scripts` | fast | The app's `lint`, `typecheck` and `test` npm scripts pass (each skipped if absent). |
| `http-smoke` | full | The running app answers every URL in `HOTEL_SMOKE_URLS` with a success status. |

### `python-lint`

Each test runs [ruff](https://docs.astral.sh/ruff/), which is installed with hotel, with
one group of rules switched on:

| Test | Fails when the code has | ruff rules |
|---|---|---|
| `no-broken-code` | syntax errors, undefined names, comparisons that can never work | `E9` `F63` `F7` `F82` |
| `no-unused-code` | unused imports or variables, a function defined twice | `F401` `F811` `F841` `F842` |
| `no-magic-numbers` | a bare number in a comparison, such as `retries > 7` (0 and 1 are allowed; test files are exempt) | `PLR2004` |
| `no-swallowed-errors` | a bare `except:`, or an `except` that silently passes or continues | `E722` `S110` `S112` |
| `no-debugger-leftovers` | `breakpoint()` or `pdb` calls | `T10` |
| `consistent-naming` | names that break Python convention | `N` |
| `no-common-bugs` | well-known bug patterns such as mutable default arguments | `B` |

Every app is held to the same rules: the suite uses its own `ruff.toml` and ignores the
app's ruff settings. To exempt one line, end it with `# noqa: RULE`, which stays visible in
the code. `no-magic-numbers` only sees numbers used in comparisons; that is the limit of
ruff's rule.

## Changing tests

Tests are added and replaced through two commands, so that every change is on record.
This is the only way an AI agent is meant to change tests.

```bash
hotel add can-sign-up --suite signup \
  --run "{app_python} -m pytest -q {test_dir}" \
  --file scratch/test_signup.py \
  --description "A new visitor can create an account." \
  --why "Sign-up was added in this change."

hotel edit can-sign-up --suite signup ...   # same options; give the whole new test
```

- `add` creates `suites/<suite>/<test>/` in the app, copies in any `--file`, and lists the
  suite in `hotel.toml` if it is new. With `--shared` the test goes into hotel's own
  `suites/` folder instead, for tests general enough to be useful to any app.
- `edit` replaces a test and keeps the old version beside it as `<test>_old` (then
  `_old2`, `_old3`, ...). Old versions never run.
- There is no command that removes a test.
- Every add and edit appends one line to `changes.txt` in the suites folder it touched:
  when, what, which test, and the reason given with `--why`.

Shared tests need hotel installed linked to this folder (the `--editable` install above).
They take effect on this machine immediately; push this repo to share them further.

## Running automatically

The runner knows nothing about any AI tool. `hotel test` exiting 0 or 1 is the whole
contract, so anything that can run a command can use it. Adapters wire that contract into
specific tools, per project:

| Adapter | Installs | Runs | Covers |
|---|---|---|---|
| `claude` | a Stop hook in `.claude/settings.json` | fast tier when Claude finishes a turn | Claude Code |
| `git` | `pre-commit` and `pre-push` hooks | fast tier on commit, full tier on push | everyone: people and every AI tool |
| `agents` | a section in `AGENTS.md` | whenever the agent follows the instruction | AI agents that read `AGENTS.md` |

The `claude` and `git` adapters **enforce** the rule. The `agents` adapter **asks** for it,
because most AI tools have no hook to enforce with; pair it with `git`.

Automatic runs skip themselves when no source file has changed since the last passing run,
so a turn with no edits costs nothing.

With `on_fail = "block"`, a failing run sends Claude back to fix the cause, up to
`max_attempts` times in a row, then lets it stop and tells you what is still failing.
A blocked commit can be bypassed once with `git commit --no-verify`.

## Developing hotel

```bash
uv sync
hotel test --full
```

hotel is tested by its own suites: see [hotel.toml](hotel.toml). `python-lint` checks the
code, `tests/unit` covers the internals and `tests/e2e` runs the real command line against
throwaway apps.

Requires Python 3.11+ and macOS or Linux.
