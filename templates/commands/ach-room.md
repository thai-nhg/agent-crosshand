---
description: agent-crosshand - open a room where kiro and agy work on one goal together, each in its own terminal window (Windows)
argument-hint: <goal>
allowed-tools: Bash(uv run .claude/room.py:*), PowerShell(uv run .claude/room.py:*)
---

The user wants a room for this goal: $ARGUMENTS

If the goal is empty, run `uv run .claude/room.py status`, show its output and stop. Otherwise:

1. Start the hub with `run_in_background: true` (it runs until the room is closed): `uv run .claude/room.py start "<goal>"`. Write the goal so that it stands on its own: what to find out or decide, the exact files, what the result must contain. Add `--writer kiro` (or `agy`) only if the user wants files changed, `--lead agy` if agy should lead. Two terminal windows open. If it prints an error instead, tell the user and stop.
2. Run `uv run .claude/room.py wait` with a timeout of 600000 ms. Exit 0: it printed something to act on. Exit 3: nothing yet, run it again. Exit 1: there is no open room any more.
3. Act on what it printed, then go back to step 2:
   - `[kiro -> user] …`: show it to the user and send the user's answer with `uv run .claude/room.py send kiro "<answer>" --from user`.
   - `! kiro asks for a permission in its window`: tell the user to answer there. Never answer it yourself.
   - `! the message limit is reached`: say what was agreed so far and ask whether to go on (`uv run .claude/room.py resume`).
   - `! every agent is idle and nobody sent the result`: ask the lead for it with `uv run .claude/room.py send <lead> "<question>"`.
   - `[… -> orchestrator] …`: the lead's result. Check its file:line claims yourself before you rely on them.
4. When the result is in and nothing is open, run `uv run .claude/room.py stop` (it closes the windows), then report the result, what you checked, and any file that was changed.
