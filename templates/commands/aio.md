---
description: AI Orchestration kit - overview, panel or probe
argument-hint: overview | panel | probe
allowed-tools: Bash(uv run .claude/panel.py:*), Bash(uv run .claude/probe.py:*), Bash(uv run scripts/panel.py:*), Bash(uv run scripts/probe.py:*)
---

Subcommand: `$ARGUMENTS`

The kit scripts are in `.claude/` (a project the kit was installed into) or in `scripts/` (the kit repo itself). Use whichever folder has `panel.py`; below it is `<dir>`. Run from the project root.

- `overview` or empty: run `uv run <dir>/panel.py --overview` and show its output as-is in a code block. Add nothing else.
- `panel`: run `uv run <dir>/panel.py` with `run_in_background: true` (it serves until stopped and opens the browser itself). Read the `Panel: <url>` line from its output and give the user the URL. Say the panel keeps running until they ask you to stop it (then stop that background task).
- `probe`: run `uv run <dir>/probe.py` (no AI call) and report its summary: agents found, model counts, errors, not found.
- anything else: reply with the usage: `/aio overview` (text summary), `/aio panel` (open the local page), `/aio probe` (rescan agent CLIs).
