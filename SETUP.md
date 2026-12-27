# SETUP.md

Steps for an agent (Claude Code, Codex, ...) to set up this kit for a user who has just cloned it.
Run them in order and report the result of each step in one line. Ask the user only for the target project path if it is not given.

`<kit>` = the folder that contains this file. `<project>` = the user's project folder.

## 1. Check prerequisites
- `uv --version` must work. If not: tell the user to install uv (https://docs.astral.sh/uv/) and stop.
- Check which worker CLIs are installed. At least one is needed:
  - Windows: `where agy codex kiro-cli copilot`
  - macOS/Linux: `command -v agy codex kiro-cli copilot`
- If a CLI is installed but not on PATH (example: Kiro puts `kiro-cli.exe` in `%LOCALAPPDATA%\Kiro-Cli`), tell the user which folder to add to PATH. Do not change PATH without asking.

## 2. Install into the project
Preferred (global command, no clone needed; ask the user before installing it globally):
```
uv tool install agent-crosshand
agent-crosshand install <project>
```
(`uv tool install git+https://github.com/thai-nhg/agent-crosshand` gets the newest commit instead of the newest PyPI release.)
From the clone instead: `uv run <kit>/scripts/install.py <project>`.
This creates `<project>/.claude/` (delegate.py, probe.py, panel.py, room.py, room_mcp.py, console_win.py + role docs + the `/ach-overview`, `/ach-panel`, `/ach-probe`, `/ach-room` commands in `commands/ach-*.md`), `<project>/.agents/skills/ach/SKILL.md` (the same commands for Codex and agy), probes the agent CLIs on this machine into `~/.agent-crosshand/agents.json` (no AI call), plus `AGENTS.md`, `CLAUDE.md` and `.handoff/STATE.md` if they are missing, and adds `.handoff/` to the project's `.gitignore`. It never overwrites the project's own files except these scripts in `.claude/`, `.claude/commands/ach-*.md` (and the old `aio.md`, `aio-*.md` and `.agents/skills/aio/`, which it removes), `.agents/skills/ach/` and `.claude/crosshand/`. Report the probe summary it prints (agents found, model counts, any not found).

## 3. Permission rule (Claude Code only)
In `<project>/.claude/settings.json`, add `"Bash(uv run .claude/delegate.py:*)"`, `"Bash(uv run .claude/probe.py:*)"` and `"Bash(uv run .claude/room.py:*)"` to `permissions.allow`:
- If the file is missing, create it as `{"permissions": {"allow": ["Bash(uv run .claude/delegate.py:*)", "Bash(uv run .claude/probe.py:*)", "Bash(uv run .claude/room.py:*)"]}}`.
- If it exists, merge the rule in and keep every existing key.

## 4. Fill in the project section
Replace the `<one or two lines ...>` placeholder in `<project>/AGENTS.md` with the project's stack and how to run or test it. Read the project's README or manifest files (package.json, *.csproj, pyproject.toml, ...) to find this.

## 5. Smoke test
From `<project>`, for each worker found in step 1:
```
uv run .claude/delegate.py <agent> "Đọc AGENTS.md và tóm tắt trong 2 dòng"
```
Report OK, or the error for each worker (a login or quota error means the user must sign in to that CLI).

Then tell the user (do not open the panel for them): in Claude Code, typing `/ach` lists four commands: `/ach-overview` prints the agents and tier lists, `/ach-panel` opens a local page to change which agent/model each tier prefers and to add an agent the probe did not find, `/ach-probe` rescans the CLIs, `/ach-room <goal>` lets kiro and agy work on one goal together in their own terminal windows (Windows only) (restart Claude Code once so it sees the new commands). Same in agy (`/ach overview`) and Codex (`$ach overview`). Outside Claude Code: `uv run .claude/panel.py [--overview]`. If they skip it, the defaults from the probe are used.

## Update later
Installed with uv: `agent-crosshand upgrade <project>` (projects installed by the tool also refresh their `.claude/` by themselves, at most hourly, when the tool is newer). From a clone: `git -C <kit> pull`, then run `uv run <kit>/scripts/install.py <project>` again. `/ach-overview` prints a line when GitHub has a newer kit.
