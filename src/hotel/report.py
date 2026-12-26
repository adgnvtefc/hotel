"""Turning results into text for people and for AI agents."""

from __future__ import annotations

import os
from typing import Sequence, TextIO

from .config import Suite
from .runner import CheckResult, RunResult

_GREEN, _RED, _DIM, _BOLD = "32", "31", "2", "1"


def use_color(stream: TextIO) -> bool:
    return stream.isatty() and "NO_COLOR" not in os.environ


class Printer:
    """Prints progress as checks finish, so long suites are not silent."""

    def __init__(self, stream: TextIO, color: bool = False):
        self.stream = stream
        self.color = color

    def _paint(self, text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def _line(self, text: str = "") -> None:
        print(text, file=self.stream, flush=True)

    def header(self, app: str, tier: str, names: Sequence[str] = ()) -> None:
        scope = f"suites: {', '.join(names)}" if names else f"{tier} tier"
        self._line(self._paint(f"hotel · {app} · {scope}", _BOLD))

    def suite(self, suite: Suite) -> None:
        self._line(f"  {suite.name}")

    def check(self, suite: Suite, result: CheckResult) -> None:
        mark = self._paint("✓", _GREEN) if result.ok else self._paint("✗", _RED)
        extra = []
        if not result.ok and result.exit_code is not None:
            extra.append(f"exit {result.exit_code}")
        if result.note:
            extra.append(result.note)
        suffix = f"  ({'; '.join(extra)})" if extra else ""
        self._line(f"    {mark} {result.name:<28} {result.duration:6.2f}s{suffix}")
        if not result.ok:
            for line in result.tail.splitlines():
                self._line(self._paint(f"        | {line}", _DIM))
            if result.log:
                self._line(f"        full log: {result.log}")

    def summary(self, result: RunResult) -> None:
        self._line()
        self._line(summary_line(result, self._paint))
        for line in closing_lines(result):
            self._line(line)


def summary_line(result: RunResult, paint=lambda text, code: text) -> str:
    if result.skipped:
        return f"SKIPPED  {result.reason}"
    total = len(result.checks)
    if total == 0:
        return f"NOTHING TO RUN  no suites are listed for the {result.tier} tier"
    if result.ok:
        return paint(f"PASSED  {total} check{'s' if total != 1 else ''} in {result.duration:.1f}s", _GREEN)
    return paint(
        f"FAILED  {len(result.failed)} of {total} checks failed in {result.duration:.1f}s", _RED
    )


def closing_lines(result: RunResult) -> list[str]:
    """What follows the pass-or-fail line, wherever a run is reported: which failures are
    new, and how big the change is."""
    return before_lines(result) + change_lines(result)


def before_lines(result: RunResult) -> list[str]:
    """For a failed run with something to compare with: how each failed check did before this
    change, then how many of the failures are new."""
    told = [(suite.name, check) for suite in result.suites for check in suite.checks if check.before]
    if not told:
        return []
    lines = [f"  {suite} › {check.name}: {check.before}" for suite, check in told]
    new = sum(1 for _, check in told if check.new)
    unsure = sum(1 for _, check in told if check.new is None)
    count = f"{new} failure{' is' if new == 1 else 's are'} new in this change"
    if unsure:
        count += f", and {unsure} could not be told"
    return [*lines, count]


def change_lines(result: RunResult) -> list[str]:
    """How big the change is, and a second line when it is large enough to need another reader."""
    if result.size is None or result.since is None or not result.size.files:
        return []
    size = result.size
    files = f"{size.files} file{'s' if size.files != 1 else ''}"
    lines = [f"this change: {files}, +{size.added:,} -{size.removed:,} lines since {result.since.name}"]
    if size.large:
        lines.append("large change: have someone who did not write it read it before it is merged")
    return lines


def failures(result: RunResult) -> str:
    """Only what failed, with output tails: the text handed back to an AI agent to act on."""
    blocks = []
    for suite in result.suites:
        for check in suite.checks:
            if check.ok:
                continue
            detail = []
            if check.exit_code is not None:
                detail.append(f"exit {check.exit_code}")
            if check.note:
                detail.append(check.note)
            if check.before:
                detail.append(check.before)
            head = f"✗ {suite.name} › {check.name}"
            if detail:
                head += f"  ({'; '.join(detail)})"
            lines = [head]
            lines += [f"    | {line}" for line in check.tail.splitlines()]
            if check.log:
                lines.append(f"    full log: {check.log}")
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
