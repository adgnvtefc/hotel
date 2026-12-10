// The shared rules for JavaScript code. To add a rule, add a line to `rules` below.
// Rule names are ESLint's: https://eslint.org/docs/latest/rules/
// The groups match the Python rules in ../python-lint/ruff.toml.

import { execFileSync } from "node:child_process";
import js from "@eslint/js";
import globals from "globals";

// Files git ignores (build output, local data) are not checked, as ruff skips them for Python.
// Outside a git repository nothing is skipped this way.
function ignoredByGit() {
  try {
    const listed = execFileSync("git", ["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
      { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
    return listed.split("\0").filter(Boolean).map((path) => (path.endsWith("/") ? `${path}**` : path));
  } catch {
    return [];
  }
}

// A number used in a comparison (0 and 1 are allowed), such as `retries > 7`.
// ESLint's own no-magic-numbers rule flags every bare number, not only comparisons.
// This narrower check keeps JavaScript on the same rule as Python.
const MAGIC_NUMBER_IN_COMPARISON =
  "BinaryExpression[operator=/^(===?|!==?|<=?|>=?)$/] > Literal[raw=/^[0-9.]/]:not([value=0]):not([value=1])";

const noMagicNumbers = [
  "error",
  {
    selector: MAGIC_NUMBER_IN_COMPARISON,
    message: "Magic number in a comparison. Give it a name, such as MAX_RETRIES.",
  },
];

// Not too big to explain: the limits. These are the same numbers as in ../python-lint/ruff.toml.
const MAX_PATHS = 15;   // paths through one function: every if, loop, case, && and || adds one
const MAX_INPUTS = 5;   // inputs one function may take
const MAX_NESTING = 4;  // blocks inside blocks, such as an if inside a loop inside an if

// A test marked `.only` makes the other tests skip, so a passing run proves much less.
const noTestsLeftAlone = [
  "error",
  ...["test", "it", "describe"].map((object) => ({
    object,
    property: "only",
    message: "A test marked .only makes the other tests skip. Take .only off.",
  })),
];

export default [
  {
    // Folders that hold other people's code or generated code are not checked.
    // Kept versions of replaced tests (`hotel edit` names them NAME_old) are not checked.
    ignores: [
      "**/dist/**", "**/build/**", "**/coverage/**", "**/vendor/**", "**/*.min.js",
      "**/.hotel/**", "**/.venv/**", "**/.next/**",
      "**/*_old/**", "**/*_old[0-9]*/**",
      ...ignoredByGit(),
    ],
  },
  {
    files: ["**/*.js", "**/*.mjs", "**/*.cjs"],
    languageOptions: {
      ecmaVersion: "latest",
      // Names the browser and Node provide, such as `document` and `process`.
      globals: { ...globals.browser, ...globals.node },
    },
    linterOptions: {
      // Exemptions stay honest: an `eslint-disable` comment that switches nothing off fails.
      reportUnusedDisableDirectives: "error",
    },
    rules: {
      // No broken code: ESLint's own list of code that is almost certainly a mistake
      // (undefined names, unreachable code, duplicate keys, comparisons that can never work).
      // Syntax errors are always reported.
      ...js.configs.recommended.rules,

      // No unused code: unused variables, imports and function inputs.
      // A name that starts with `_` is allowed to go unused, and so is a name taken out of an
      // object only to leave it behind, as `from` in `({ from, ...rest }) => rest`.
      "no-unused-vars": ["error", {
        argsIgnorePattern: "^_", varsIgnorePattern: "^_", caughtErrorsIgnorePattern: "^_",
        ignoreRestSiblings: true,
      }],

      // No magic numbers: a number in a comparison needs a name (0 and 1 are allowed).
      "no-restricted-syntax": noMagicNumbers,

      // No swallowed errors: no catch that only rethrows. An empty `catch {}` is allowed:
      // apps use it on purpose for best-effort work, such as reading browser storage.
      // Other empty blocks, such as an empty `if {}`, still fail.
      "no-empty": ["error", { allowEmptyCatch: true }],
      "no-useless-catch": "error",

      // No debugger leftovers: `debugger` statements.
      "no-debugger": "error",

      // Consistent naming: camelCase names, CapitalisedClasses, UPPERCASE_CONSTANTS.
      // Property names are not checked, because data from outside often uses snake_case.
      "camelcase": ["error", { properties: "never", ignoreDestructuring: true, ignoreImports: true }],
      "new-cap": ["error", { capIsNew: false }],

      // No common bugs.
      "eqeqeq": ["error", "smart"],           // == instead of ===
      "array-callback-return": "error",       // a .map() or .filter() function that returns nothing
      "no-self-compare": "error",             // x === x
      "no-template-curly-in-string": "error", // "${name}" in ordinary quotes, where it is not filled in
      "no-promise-executor-return": "error",  // returning a value from `new Promise(...)`
      "no-var": "error",                      // `var`, which leaks out of its block; use let or const
      "prefer-const": "error",                // `let` for a name that never gets a new value
      "no-throw-literal": "error",            // throwing a string, which carries no stack trace
      "prefer-promise-reject-errors": "error", // rejecting a promise with something that is not an Error
      "no-new-wrappers": "error",             // new String(), new Number(), new Boolean()
      "no-extend-native": "error",            // adding methods to Array, Object and other built-ins
      "radix": "error",                       // parseInt() without saying which base, such as 10
      "guard-for-in": "error",                // a for...in loop that also walks inherited properties
      "no-sequences": "error",                // the comma operator, as in `a = (b, c)`
      "no-return-assign": "error",            // `return x = 1`, usually a typo for ===
      "no-unused-expressions": "error",       // a line that works out a value and drops it
      "default-param-last": "error",          // an optional input placed before a required one

      // No unsafe code: text run as code.
      "no-eval": "error",                     // eval(text)
      "no-implied-eval": "error",             // setTimeout("text", ...), which is eval in disguise
      "no-new-func": "error",                 // new Function("text")
      "no-script-url": "error",               // a "javascript:" link

      // Not too big to explain: a function with too many paths through it, too many inputs,
      // or blocks nested too deep. The limits are named at the top of this file.
      "complexity": ["error", { max: MAX_PATHS }],
      "max-params": ["error", { max: MAX_INPUTS }],
      "max-depth": ["error", { max: MAX_NESTING }],

      // Exemptions stay honest: no test left marked to run alone. (Unused `eslint-disable`
      // comments are reported by `linterOptions` above.)
      "no-restricted-properties": noTestsLeftAlone,
    },
  },
  {
    // Tests compare results against literal expected values; that is what a test is.
    files: [
      "**/test/**", "**/tests/**", "**/__tests__/**",
      "**/*.test.js", "**/*.test.mjs", "**/*.test.cjs",
      "**/*.spec.js", "**/*.spec.mjs", "**/*.spec.cjs",
    ],
    languageOptions: {
      globals: { ...globals.mocha, ...globals.jest },
    },
    rules: {
      "no-restricted-syntax": "off",
    },
  },
];
