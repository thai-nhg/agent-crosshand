---
description: AI Orchestration kit - open the local panel page (priority list, agents, log)
allowed-tools: Bash(uv run .claude/panel.py), PowerShell(uv run .claude/panel.py)
---

Run `uv run .claude/panel.py` with `run_in_background: true` (it serves until stopped and opens the browser itself; an inline command would block). Read the `Panel: <url>` line from its output and give the user the URL. Say the panel keeps running until they ask you to stop it (then stop that background task).
