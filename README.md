# hotel

A test runner that hosts **suites** of tests for any application. An app says which
suites it wants, and `hotel test` runs them and reports pass or fail.

hotel does not replace pytest, ruff, Playwright or any other test tool. It is the layer
above them: one command, one result format, and one place to decide what runs when.

The plan is three levels, run in this order:

| Level | What it is | Status |
|---|---|---|
| 1. Lint | A tool reads the code and flags unclean patterns. | `python-lint` and `js-lint` suites, below |
| 2. Full-app tests | The app is started and used by a script. | the tools are in hotel (see "Tools that come with hotel"), with shared phone screen checks; each app writes its own tests |
| 3. LLM tests | A model reads the code for consistency and readability. Reported only; never fails a run. | not built yet |

## Vocabulary

| Term | Meaning |
|---|---|
| **Test** | One command that passes (exit code 0) or fails. Example: `pytest -q`. Also called a check. |
| **Suite** | A named group of tests with one purpose. Example: `python-lint`. |
| **Manifest** | `hotel.toml` in an app's root folder. Lists the suites that app runs. |
| **Tier** | When a suite runs. `fast` runs every time edits are finished; `full` also runs slow suites; `live` holds suites that need the real thing (a real model, a real service) and runs only when asked for. |
| **Live port** | The port of one of the app's real, running services. Listed in the manifest so that no test can connect to it. |
| **Service** | A process a suite needs while it runs, usually the app itself. hotel starts it, waits until it answers, and stops it afterwards. This is what makes end-to-end suites possible. |
| **Adapter** | The glue that makes hotel run automatically for one tool (Claude Code, git, other AI agents). |

## Install

```bash
uv tool install --editable /path/to/hotel
npm install --prefix /path/to/hotel/suites/js-lint   # once, for the JavaScript linter
brew install gitleaks                                 # once, for the secrets suite
```

`hotel` is then available in every folder. Because the install is editable, changes to
this repo (including new shared suites) take effect immediately.

## Use it in an app

```bash
cd my-app
hotel init                        # writes hotel.toml, picking suites that fit the project
hotel test                        # run the fast tier
hotel test --full                 # also run the slow end-to-end suites
hotel test --live                 # run only the suites that need the real thing (see "The live tier")
hotel test smoke                  # run one suite by name
hotel list                        # what this app runs, and which shared suites exist
hotel new checkout-flow           # create a suite that lives in this app
hotel add / hotel edit            # add a test, or replace one (see "Changing tests")
hotel install claude git agents   # make it run automatically (see below)
```

Exit codes: `0` everything passed, `1` something failed, `2` hotel could not run
(missing or invalid `hotel.toml`). Add `--json` for machine-readable results. Full output
of every check is kept in `.hotel/logs/`.

## What a run tells you

Besides pass or fail, a run says two things about the change being worked on.

**Whether each failure is new.** hotel says which failures the change caused:

```
FAILED  2 of 4 checks failed in 9.6s
  js-lint › rules: was already failing on main, with the same output (2026-12-26 02:10)
  unit › unittest: new: it passed on main (2026-12-26 02:10)
1 failure is new in this change
```

| It says | It means |
|---|---|
| `new: it passed on main` | This change broke it. |
| `was already failing on main, with the same output` | It failed before the change and printed exactly the same. It is still a failure, and the run still fails. |
| `was already failing on main, but its output has changed since` | It failed before, but not in the same way: the change may have added to it. Counted as "could not be told". |
| `not known: hotel has no result for the code this change started from (main, commit 1a2b3c4)` | hotel has never run on exactly that commit. It will have a result once `hotel test` has run in a folder that holds it. For a branch, that is the main folder, as long as `main` has not moved on since the branch left it; if it has, bring the branch up to date with `main` first. |

`main` here always means the commit where the branch left `main`, which is why the
"not known" line names it.

The date is when hotel ran on that earlier code.

How it works: hotel never runs old code again. Every run files each check's result under
**git's id for the code exactly as it stood** (the id the code would get if it were committed
that moment: every tracked file as it is, plus new files git does not ignore). A failing run
looks up the id of the commit it is compared with. So an answer is only ever given when hotel
really ran on exactly that code, in a real folder with its packages and data in place; and
work that was tested and then committed as tested counts, with no second run.

- **"The same output"** compares everything the check printed, with folder names and
  timings taken out, by fingerprint. The output itself is not kept.
- **Where it is kept:** `hotel-results.json` in the repo's `.git` folder, shared by every
  worktree, for the 500 most recently used versions of the code. Nothing is added to the
  app's folder, and no copy of any file is stored.
- **A stray file makes "not known".** A new file git does not ignore is part of the code's
  id. If the main folder holds one, runs there are filed under an id no commit has.
- **When hotel files nothing,** because it could not be sure which code the checks saw:
  - a file changed while the checks were running;
  - the suite's service was already running, so hotel did not start this folder's copy;
  - the repository holds another repository (a submodule), or git was told to skip files
    (assume-unchanged, a sparse checkout);
  - there are more than 100 MB of new, uncommitted files that git does not ignore.

  In the last two cases every answer in that repository is "not known".
- **What can still mislead:** only what git tracks is part of the id. If the earlier run
  happened while a file git ignores was missing, or a package or hotel's shared rules were
  different, "it passed on main" or "was already failing on main" may not be true of main
  today. The date on the line is the hint: an old one deserves a fresh run in the main folder.

**How big the change is.**

```
this change: 25 files, +1,327 -70 lines since main
large change: have someone who did not write it read it before it is merged
```

The second line appears past 400 added lines (`LARGE` in [base.py](src/hotel/base.py)).
Tests passing says the code does what its author thought of; a large change needs a reader
who did not write it.

Both compare with the same commit, found by the first of these that fits:

1. On a branch with commits of its own: where the branch left `main` or `master` (this
   machine's copy or the remote's, whichever it left most recently).
2. With uncommitted changes: the last commit.
3. With commits that are not pushed: what the remote has.

Outside a git repository, or with nothing changed, neither is shown. `--json` carries both
(`change`, and `before` and `new` on each failed check).

## Where suites live

A `[[suite]]` entry in `hotel.toml` is resolved in this order:

1. **In the manifest itself**, when the entry has its own `[[suite.check]]` commands.
2. **In the app**, at `suites/<name>/suite.toml`. App-specific tests belong here, next to the code they test.
3. **Shared**, in this repo's [`suites/`](suites/) folder. Reusable across apps.

```toml
[hotel]
on_fail = "block"      # "block": stop the agent / commit until fixed. "report": show failures only.
max_attempts = 3       # how many times in a row an AI agent is sent back to fix before it may stop
live_ports = [8000]    # this app's real, running services: no test may connect to them (see "Live ports")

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
`{test_dir}` the test's own folder, `{helpers_dir}` the suite's shared helpers folder,
`{app_python}` the app's own Python, `{python}` hotel's Python. Tests also receive
`HOTEL_APP_ROOT`, `HOTEL_SUITE`, `HOTEL_SUITE_DIR`, `HOTEL_TEST_DIR`, `HOTEL_HELPERS_DIR`
and `HOTEL_TIER` as environment variables.

### Live ports

Tests must never touch an app's real services. `live_ports` makes that a rule hotel keeps,
instead of one each test has to remember:

```toml
[hotel]
live_ports = [8000, 8001]   # the model server and the gateway that really run on this machine
```

While a check runs, a connection from its tests to one of those ports on this machine is
refused, and the check fails with the line that tried:

```
✗ unittest   (exit 0; a test reached for a live service: port 8001 from chat.py:88)
```

The check fails even when the test passed. Code under test usually treats a refused
connection as "the service is down" and carries on, so the test alone would never show it.

- **How:** hotel puts a small module ([guard/sitecustomize.py](src/hotel/guard/sitecustomize.py))
  on `PYTHONPATH`. Every Python a check starts loads it before any test code, whichever
  Python that is. It is switched on last, so nothing a suite or a check sets in its own
  `env` can switch it off. If the app's Python has a `sitecustomize` of its own, that one
  still runs.
- **What counts as this machine:** `localhost`, any `127.x.x.x`, `0.0.0.0`, and the same in
  IPv6, however the address is written. Only TCP connections are refused.
- **A suite that starts its own copy of the app** (`[suite.service]`) starts it on a port
  that is not in the list. If its port is in the list, the suite's tests are **not run**:
  nothing could then stop them from reaching the real app, whenever it happens to be up.
  The started copy is guarded too, and the suite fails if it reaches for a live port.
- **A command that sets or clears `PYTHONPATH` itself** (`PYTHONPATH=src pytest`,
  `env -i …`) would switch the guard off, so in an app with `live_ports` it is not run, and
  a service started that way is not started. Put it in the suite's or the check's `env`,
  where hotel adds to it, or add to it yourself (`PYTHONPATH=src:$PYTHONPATH`).
- **Suites in the live tier are not guarded.**
- **Not covered.** The guard is a safety net for honest mistakes, not a wall:
  - a test not written in Python, or a command such as `curl`;
  - a script or Makefile the command runs that sets `PYTHONPATH` itself (hotel only reads
    the command in `hotel.toml`), and a Python started with `-I`, `-E` or `-S`;
  - a Python package that connects with its own C code instead of Python's sockets
    (some database drivers do);
  - a service reached by this machine's network name or its address on the network.

### The live tier, and tests run several times

Some things can only be checked against the real thing: does the real model sort this
message correctly? Those tests go in a suite with `tier = "live"`. `hotel test --live` runs
the live suites and nothing else; `hotel test` and `hotel test --full` never run them, and
neither does any hook.

A model does not answer the same way every time, so one passing run proves little. A test
can say how many times to run and how many of those runs must pass:

```toml
[[suite]]
name = "sorter"
tier = "live"
[[suite.check]]
name = "a-photo-alone-is-chat"
run = "python3 sorts.py photo-alone"
times = 5        # run it 5 times
need = 5         # all 5 must pass (the default; a lower number allows some misses)
```

```
✓ a-photo-alone-is-chat     11.20s  (5 of 5 runs passed)
```

`times` and `need` work in any tier, for example to catch a test that fails now and then.
With `hotel add` they are `--times` and `--need`.

A suite folder holds its tests in two ways. Both run:

```
suites/signup/
  suite.toml               the suite: description, tier, optional [[check]] blocks written by hand
  can-sign-up/             a test added with `hotel add` = one folder
    test.toml              description, run command, optional timeout, times and need
    test_signup.py         any file the test needs
  can-sign-up_old/         previous version kept by `hotel edit`; never runs
  helpers/                 files every test in the suite can use (`hotel helpers`); never runs
    fake_server.py
```

### Shared suites

| Suite | Tier | What it proves |
|---|---|---|
| `python-lint` | fast | Level 1. The Python code follows the shared rules (one rules file, described below). |
| `js-lint` | fast | Level 1. The JavaScript code follows the shared rules (one rules file, described below). |
| `secrets` | fast | Nothing private is in the repo: no key, phone number, email address or home-folder path (described below). `hotel init` adds it to every app. |
| `python-tests` | fast | The app's pytest tests pass. |
| `node-scripts` | fast | The app's `lint`, `typecheck` and `test` npm scripts pass (each skipped if absent). |
| `http-smoke` | full | The running app answers every URL in `HOTEL_SMOKE_URLS` with a success status. |

### `python-lint`

The suite is one check, `rules`. It runs [ruff](https://docs.astral.sh/ruff/), which is
installed with hotel, with the rules listed in
[`suites/python-lint/ruff.toml`](suites/python-lint/ruff.toml). To add or drop a rule,
change the `select` list in that file.

| Rule group | Fails when the code has | ruff rules |
|---|---|---|
| No broken code | syntax errors, undefined names, comparisons that can never work, a dictionary that names the same key twice (the second quietly wins), a format string that does not match its values | `E9` `F` `PLE` |
| No unused code | unused imports or variables, a function defined twice | part of `F`: `F401` `F811` `F841` `F842` |
| No magic numbers | a bare number in a comparison, such as `retries > 7` (0 and 1 are allowed; test files are exempt) | `PLR2004` |
| No swallowed errors | a bare `except:`. An `except` that only passes is allowed: apps use it on purpose for best-effort work | `E722` |
| No debugger leftovers | `breakpoint()` or `pdb` calls | `T10` |
| Consistent naming | names that break Python convention | `N` |
| No common bugs | well-known bug patterns such as mutable default arguments, `== None`, a name that hides a built-in such as `list`, a list shared by every object of a class | `B`, except `B023`; `E711`–`E714` `E721` `A001` `A002` `RUF006` `RUF012` |
| No unsafe code | `exec()` or `eval()`, loading pickle or YAML that can run code, MD5 or SHA-1 used as a secure hash, HTTPS checks turned off, a web request with no timeout, SQL put together from strings | `S102` `S307` `S301` `S506` `S324` `S501` `S113` `S608` |
| Not too big to explain | a function with more than 15 paths through it, or more than 5 inputs | `C901` `PLR0913` |
| Exemptions stay honest | a `# noqa` that does not name the rule it switches off | `PGH004` |

Each problem is reported as `file:line: RULE message`, so the rule code says which group
it belongs to.

The SQL rule flags any query built with an f-string or `+`, including safe ones that only
build a list of `?` marks. It cannot tell them apart, so exempt those lines.

Every app is held to the same rules: the suite uses its own `ruff.toml` and ignores the
app's ruff settings. To exempt one line, end it with `# noqa: RULE`, which stays visible in
the code. The magic-number rule only sees numbers used in comparisons; that is the limit
of ruff's rule. Files git ignores are not checked, nor are `vendor/` and `coverage/` folders
(the same folders JavaScript skips).

Both languages allow a function made inside a loop (ruff's `B023`, ESLint's `no-loop-func`
are off): such a function is almost always used right away, inside the same pass of the
loop, where it cannot see a later value, so the rule mostly gave false alarms.

### `js-lint`

The same idea for JavaScript. The suite is one check, `rules`. It runs
[ESLint](https://eslint.org/), which is installed inside `suites/js-lint/`, with the rules
listed in [`suites/js-lint/eslint.config.mjs`](suites/js-lint/eslint.config.mjs). The
groups match the Python ones.

| Rule group | Fails when the code has | ESLint rules |
|---|---|---|
| No broken code | syntax errors, undefined names, unreachable code, duplicate keys | ESLint's recommended list |
| No unused code | unused variables, imports or function inputs (names starting with `_` are allowed, and so is a name taken out of an object only to leave it behind, as `from` in `({ from, ...rest }) => rest`) | `no-unused-vars` |
| No magic numbers | a bare number in a comparison, such as `retries > 7` (0 and 1 are allowed; test files are exempt) | a narrowed `no-restricted-syntax` |
| No swallowed errors | a catch that only rethrows, or any other empty block such as `if {}`. An empty `catch {}` is allowed: apps use it on purpose for best-effort work, such as reading browser storage | `no-empty` `no-useless-catch` |
| No debugger leftovers | `debugger` statements | `no-debugger` |
| Consistent naming | variable and function names that are not camelCase, classes that are not capitalised | `camelcase` `new-cap` |
| No common bugs | `==` instead of `===`, a `.map()` function that returns nothing, `var`, a `let` that never changes, throwing a string instead of an Error, and similar | `eqeqeq` `array-callback-return` `no-self-compare` `no-template-curly-in-string` `no-promise-executor-return` `no-var` `prefer-const` `no-throw-literal` `prefer-promise-reject-errors` `no-new-wrappers` `no-extend-native` `radix` `guard-for-in` `no-sequences` `no-return-assign` `no-unused-expressions` `default-param-last` |
| No unsafe code | text run as code: `eval()`, `setTimeout("text")`, `new Function("text")`, a `javascript:` link | `no-eval` `no-implied-eval` `no-new-func` `no-script-url` |
| Not too big to explain | a function with more than 15 paths through it or more than 5 inputs, or blocks nested more than 4 deep | `complexity` `max-params` `max-depth` |
| Exemptions stay honest | an `eslint-disable` comment that switches nothing off, or a test left marked `.only` | `reportUnusedDisableDirectives`, a narrowed `no-restricted-properties` |

Each problem is reported under its file as `line:column  error  message  rule-name`.

Every app is held to the same rules: the suite ignores the app's own ESLint settings. As
with ruff, files git ignores are not checked. To
exempt one line, put `// eslint-disable-next-line RULE` on the line above it.

Limits:

- Only `.js`, `.mjs` and `.cjs` files are checked. TypeScript and JSX files are not.
- ESLint's own magic-number rule flags every bare number, including `ms * 2`. The check
  here is narrowed to comparisons so that JavaScript and Python follow the same rule.
- The size limits are the same numbers in both languages, but the two tools count paths
  a little differently, and ruff has no finished rule for nesting depth, so only JavaScript
  checks that.
- ESLint cannot require an `eslint-disable` comment to name a rule, as ruff can for `# noqa`.

### `secrets`

The suite is one test, `scan` ([`suites/secrets/scan/check.py`](suites/secrets/scan/check.py)).
It reads every file git does not ignore, and every line added by a commit that is on no
remote yet: a key that was committed and then removed is still pushed with the history.

Keys are found by [gitleaks](https://github.com/gitleaks/gitleaks), an established, free
scanner (MIT license) that runs on this machine and knows the key formats of hundreds of
services. Its own rules are used as they come;
[`gitleaks.toml`](suites/secrets/scan/gitleaks.toml) only adds the `not-a-secret` exemption.
Gitleaks does not look for personal details, so the check finds those itself. Without
gitleaks installed (`brew install gitleaks`) the test fails rather than pass unchecked.

| Kind | Fails when it finds |
|---|---|
| `key` | Anything gitleaks finds. The report names gitleaks' rule: `key (github-pat)`. |
| `phone` | A phone number: `+` and 10 to 15 digits, or a US number written with separators. Ten bare digits are not flagged; they could be anything. |
| `email` | An email address. |
| `home path` | A path into someone's home folder, which names the account: `/Users/<name>/`. |

It prints where, never what: `notify.py:2: phone`. For a commit: `config.py: key (github-pat),
added in commit 3f2a91c and gone from the file since`.

A value is not reported when it says it is made up, so write examples and test data that way:

- a phone number with 555 as its area code or exchange: `+15550001111`
- an address at `example.com` (or `.example`, `.test`), or a `noreply` address
- a key that is plainly not random, such as `sk-xxxxxxxx`: gitleaks passes over those
- a home folder of `you`, `me`, `name` or `user`; or write `~` or a placeholder instead

Anything else that is meant to be there (a contact address on a public page) is exempted by
writing `not-a-secret` on its line, which stays visible in the file.

Not read: files git ignores, files over 1 MB, files that are not text, lock files, and the
folders `vendor/`, `node_modules/` and `coverage/`. An app that keeps someone else's files
in its repo names those paths, separated by spaces:

```toml
[[suite]]
name = "secrets"
env = { HOTEL_SECRETS_SKIP = "data/downloads assets/original.pixil" }
```

Limits:

- Gitleaks' general rule (`generic-api-key`) can fire on minified code. Copied libraries
  belong in `HOTEL_SECRETS_SKIP`.
- The personal-detail patterns are our own; gitleaks has none.
- A person's name is not found. Nothing can tell a name from a word.
- A commit that is already on a remote is not read. This check is about what a push would add.
- A key found in a commit can't be exempted with a comment. Take it out of the history
  before pushing, and treat the key as leaked if the repo was ever shared.

## Tools that come with hotel

These are installed with hotel, so an app installs nothing to use them. The Python tools
run from a test command with `{python} -m ...`.

| Tool | What it is for |
|---|---|
| [ruff](https://docs.astral.sh/ruff/) | Checks Python code against the shared rules. |
| [ESLint](https://eslint.org/) | Checks JavaScript code against the shared rules. Lives in `suites/js-lint/node_modules`, installed with npm. |
| [pytest](https://docs.pytest.org/) | Runs test files. |
| [Playwright](https://playwright.dev/python/) with `pytest-playwright` | Drives a real browser from a pytest test file: open a page, click, check what is shown. |

Playwright uses the Chrome already installed on the machine, so no browser is downloaded:

```bash
{python} -m pytest -q --browser-channel chrome {test_dir}
```

### Phone screen checks

`hotel.phone` checks that a screen fits a phone, for apps people use on one. It is a
helper for Playwright tests, not a suite that runs on its own: a test opens the screens
that should fit, so screens that are meant to scroll (a reading page, a long list) are
simply not checked.

```python
from hotel.phone import SIZES, fit_problems, input_problems, viewport_problems

for width, height in SIZES:                      # a small iPhone and a large one
    page.set_viewport_size({"width": width, "height": height})
    page.goto(url)
    assert fit_problems(page, may_scroll=".chat-messages") == []
```

| Check | Reports |
|---|---|
| `fit_problems(page, may_scroll=None)` | The page scrolling, any part of it scrolling, and any button, link, field or heading cut off by the window's edges. `may_scroll` is a CSS selector for parts meant to scroll; they and what is inside them are skipped. |
| `viewport_problems(page)` | Pinch-to-zoom turned off for the whole page by the viewport tag (`maximum-scale=1` or `user-scalable=no`). |
| `input_problems(page)` | Text boxes with text under 16px, which iPhone zooms in on. |

Each returns a list of plain sentences; an empty list passes. The sizes are 375×667 and
430×932. What these can't check: the on-screen keyboard, which needs a real iPhone or
the simulator.

## Changing tests

Tests are added and changed through three commands, so that every change is on record.
This is the only way an AI agent is meant to change tests.

```bash
hotel add can-sign-up --suite signup \
  --run "PYTHONPATH={helpers_dir} {app_python} -m pytest -q {test_dir}" \
  --file scratch/test_signup.py \
  --description "A new visitor can create an account." \
  --why "Sign-up was added in this change."

hotel edit can-sign-up --suite signup \
  --file scratch/test_signup.py --why "Fix the expected welcome text."

hotel helpers --suite signup --file scratch/fake_server.py \
  --why "The sign-up and log-in tests both need a fake server."
```

- `add` creates `suites/<suite>/<test>/` in the app, copies in any `--file`, and lists the
  suite in `hotel.toml` if it is new. With `--shared` the test goes into hotel's own
  `suites/` folder instead, for tests general enough to be useful to any app.
- `edit` changes a test. Give `--why` and only what changes: `--run`, `--description`,
  `--timeout`, `--times`, `--need`, `--file` (adds a file or replaces one of the same name)
  or `--remove-file NAME`.
  Everything else is kept. The old version is kept beside it as `<test>_old` and never runs.
- `helpers` adds, replaces or removes files in `suites/<suite>/helpers/`, for files several
  tests share, such as a fake server. A test's command finds the folder at `{helpers_dir}`.
  The old version is kept as `helpers_old`, as with `edit`.
- Kept copies do not pile up. When git already holds a kept copy, exactly as it is, the next
  `edit` or `helpers` change to the same test removes it, since git history keeps it. A copy
  git does not hold yet stays, so no version is lost before it is committed. Outside a git
  repository, copies are never removed.
- There is no command that removes a test.
- Every change appends one line to `changes.txt` in the suites folder it touched: when, what,
  which test, the reason given with `--why`, and which copies were kept or removed.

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

## Two rules hotel cannot check

`hotel install agents` writes these into `AGENTS.md` with the rest. No tool enforces them.

1. **A large change, or one that crosses projects, gets a reader who did not write it**
   before it is merged. hotel says when a change is large; it cannot know that the work
   spans several repos. Example: a change of 1,300 lines passed 1,261 tests and a rehearsal
   with the real model, and a second reader still found three bugs in ten minutes.
2. **A promise gets a test that would fail if the promise were false.** When a README or a
   design says "the photo's location is removed", there is a test that puts in a photo with a
   location and checks that it is gone. A test that only shows the feature running is not that
   test. Example: a system command for shrinking photos ran without error and kept the location.

## Developing hotel

```bash
uv sync
npm install --prefix suites/js-lint
hotel test --full
```

hotel is tested by its own suites: see [hotel.toml](hotel.toml). `python-lint` checks the
code, `tests/unit` covers the internals and `tests/e2e` runs the real command line against
throwaway apps.

Requires Python 3.11+ and macOS or Linux.
