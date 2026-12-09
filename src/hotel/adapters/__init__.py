"""Adapters connect hotel to whatever is editing the app.

The runner itself knows nothing about any AI tool: `hotel test` exits 0 on pass and 1 on
failure, and that is the whole contract. Each adapter only translates that contract into
one tool's way of running a command automatically:

    claude   a Claude Code Stop hook (runs when Claude finishes a turn)
    git      pre-commit / pre-push hooks (catches every editor, human or AI)
    agents   a section in AGENTS.md (the instruction file most AI coding agents read)
"""
