// The shared rules for JavaScript code. To add a rule, add a line to `rules` below.
// Rule names are ESLint's: https://eslint.org/docs/latest/rules/
// The groups match the Python rules in ../python-lint/ruff.toml.

import js from "@eslint/js";
import globals from "globals";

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

export default [
  {
    // Folders that hold other people's code or generated code are not checked.
    // Kept versions of replaced tests (`hotel edit` names them NAME_old) are not checked.
    ignores: [
      "**/dist/**", "**/build/**", "**/coverage/**", "**/vendor/**", "**/*.min.js",
      "**/.hotel/**", "**/.venv/**", "**/.next/**",
      "**/*_old/**", "**/*_old[0-9]*/**",
    ],
  },
  {
    files: ["**/*.js", "**/*.mjs", "**/*.cjs"],
    languageOptions: {
      ecmaVersion: "latest",
      // Names the browser and Node provide, such as `document` and `process`.
      globals: { ...globals.browser, ...globals.node },
    },
    rules: {
      // No broken code: ESLint's own list of code that is almost certainly a mistake
      // (undefined names, unreachable code, duplicate keys, comparisons that can never work).
      // Syntax errors are always reported.
      ...js.configs.recommended.rules,

      // No unused code: unused variables, imports and function inputs.
      // A name that starts with `_` is allowed to go unused.
      "no-unused-vars": ["error", {
        argsIgnorePattern: "^_", varsIgnorePattern: "^_", caughtErrorsIgnorePattern: "^_",
      }],

      // No magic numbers: a number in a comparison needs a name (0 and 1 are allowed).
      "no-restricted-syntax": noMagicNumbers,

      // No swallowed errors: no empty `catch {}` block, no catch that only rethrows.
      "no-empty": "error",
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
      "no-loop-func": "error",                // a function in a loop that captures the loop variable
      "no-template-curly-in-string": "error", // "${name}" in ordinary quotes, where it is not filled in
      "no-promise-executor-return": "error",  // returning a value from `new Promise(...)`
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
