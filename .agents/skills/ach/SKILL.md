---
name: ach
description: agent-crosshand commands - "ach overview" (text summary of agents, tier lists, recent calls), "ach panel" (open the local panel page), "ach probe" (rescan agent CLIs), "ach room" (state of the open room of agents). Use only when the user asks for ach overview, panel, probe or room.
metadata:
  internal: true
---

# ach

The user typed `ach` followed by a subcommand (`overview`, `panel`, `probe` or `room`; none means `overview`).

The kit scripts are in `.claude/` (a project the kit was installed into) or in `scripts/` (the kit repo itself). Use whichever folder has `panel.py`; below it is `<dir>`. Run from the project root. None of these call an AI model.

- `overview`: run `uv run <dir>/panel.py --overview` and show its output as-is in a code block. Add nothing else.
- `panel`: the panel is a local web server that runs until stopped, so do not run it in the foreground (it would block this turn). Start it in its own window, where it opens the browser itself and prints its URL:
  - Windows: `Start-Process uv -ArgumentList 'run','<dir>/panel.py'` (closing that window stops it)
  - macOS/Linux: `mkdir -p .handoff && nohup uv run <dir>/panel.py > .handoff/panel.out 2>&1 &`, then read the `Panel: <url>` line from `.handoff/panel.out` (stop it with `pkill -f <dir>/panel.py`)
  If your sandbox does not allow starting it, tell the user to run `uv run <dir>/panel.py` in a terminal.
- `probe`: run `uv run <dir>/probe.py` and report its summary: agents found, model counts, errors, not found.
- `room`: run `uv run <dir>/room.py status` and show its output as-is in a code block. To open a room, tell the user to run `uv run <dir>/room.py start "<goal>"` in a terminal (Windows only; it opens one window per agent), or `/ach-room <goal>` in Claude Code.
- anything else: reply with the usage: `ach overview` (text summary), `ach panel` (open the local page), `ach probe` (rescan agent CLIs), `ach room` (state of the open room).
