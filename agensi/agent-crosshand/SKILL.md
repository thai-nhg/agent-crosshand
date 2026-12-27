---
name: agent-crosshand
description: Hand work from your main coding agent (Claude Code, Codex, Antigravity) to other agent CLIs running headless - Codex, Antigravity agy, Kiro, Copilot or a custom CLI - for reviews, planning, codebase reading and second opinions. Installs the agent-crosshand kit into a project, then dispatches with delegate.py (auto agent choice, quota fallback, sessions, gate and review), or opens a room where Kiro and agy discuss one goal in their own terminal windows (Windows). Use when the user asks to set up agent-crosshand, delegate or offload a task to another agent, get an independent review, run several agents in parallel, or let agents talk to each other.
version: 1.1.1
---

# agent-crosshand

You are the orchestrator. Other agent CLIs on this machine are your workers: you send each one a short brief, it runs headless in the project folder and prints only its answer. Shared context lives in the project's files (`AGENTS.md`, `.handoff/STATE.md`), not in a chat session.

## 1. Set up (once per project)

Run these in order and report each result in one line. Ask the user only for the project path if it is not the current folder.

1. `uv --version` must work. If not, tell the user to install uv and stop.
2. Find the worker CLIs (at least one is needed):
   - Windows: `where agy codex kiro-cli copilot`
   - macOS/Linux: `command -v agy codex kiro-cli copilot`
   If a CLI is installed but not on PATH, tell the user which folder to add. Do not change PATH yourself.
3. Ask the user before a global install, then:
   ```
   uv tool install agent-crosshand
   agent-crosshand install <project>
   ```
   This creates `<project>/.claude/` (delegate.py, probe.py, panel.py, the room scripts, role files in `crosshand/`, the `/ach-*` commands), `.agents/skills/ach/`, `AGENTS.md`, `CLAUDE.md` and `.handoff/STATE.md` if missing, adds `.handoff/` to `.gitignore`, and probes the CLIs into `~/.agent-crosshand/agents.json` (no AI call). Report the probe summary it prints.
4. Claude Code only: in `<project>/.claude/settings.json` add `"Bash(uv run .claude/delegate.py:*)"`, `"Bash(uv run .claude/probe.py:*)"` and `"Bash(uv run .claude/room.py:*)"` to `permissions.allow`. Create the file if missing; otherwise merge and keep every existing key.
5. Replace the placeholder in the Project section of `<project>/AGENTS.md` with the stack and how to run and test it (read the README or manifest files).
6. Smoke test each worker found: `uv run .claude/delegate.py <agent> "Read AGENTS.md and summarize it in 2 lines" --label smoke`. A login or quota error means the user must sign in to that CLI.

Update later: `agent-crosshand upgrade <project>`.

## 2. Dispatch

From the project root:
```
uv run .claude/delegate.py <auto|agy|codex|kiro|copilot|custom> "<brief>" --label <task> [options]
```
- Read-only unless `--write`. Only one writer at a time (`.handoff/write.lock`; a second one fails fast).
- `auto` picks the agent from the role's tier (`requirement`, `architecture` = deep; others = standard) using the machine's priority list. On a quota/login/missing/timeout error it moves on to the next agent; the answer then ends with `agent: <name>`. A named agent moves on only with `--fallback` (kit 1.1.0 does not print `agent:` then; `--json` names it).
- `--role <name>`: orchestrator, requirement, architecture, reviewer, testing, backend-dotnet, frontend-react, database, workflow-feature, workflow-bugfix, workflow-code-review, workflow-cicd-review (`--list-roles` prints them).
- `--diff` appends the changed files to the brief (secret-looking files are left out).
- `--model <id>`, `--effort <lvl>`, `--timeout <s>` (default 900), `--json` (adds model, seconds, tokens).
- After a `--write`, add `--gate` (runs the command in `.claude/gate.txt`, e.g. the test command; exit 3 = failed) and `--review` (a different agent reviews the diff read-only) instead of reading the whole diff yourself.
- `--dry-run` shows which agents would be tried, with no AI call.
- Run several read-only workers in parallel as background shell commands.

Examples:
```
uv run .claude/delegate.py auto "Review the changes" --role reviewer --diff --label auth-review
uv run .claude/delegate.py kiro "Read src/app.py and summarize it in 3 lines" --label app-summary
uv run .claude/delegate.py codex "Add tests for parse_date in tests/" --write --gate --review --label date-tests
```

## 3. Writing a brief

Brief = goal, the exact files to read, the definition of done, and "reply in <=15 lines". Name files explicitly: agy in headless mode cannot explore directories. Workers cannot run builds or tests: run them yourself and paste the command and the relevant output into the brief.

Delegate heavy reading, long loops, or when an independent opinion is wanted. Do small tasks yourself.

## 4. Reading the answer

- The answer ends with `session: <id>`. Follow up in the same conversation with `--session <id>` (always the explicit id; use the agent name from `agent:`, not `auto`).
- Workers cite `file:line` and how they checked. Verify each finding before acting on it.
- Exit 4: the worker waits. Its answer ends with `needs: allow <server>/<tool>` or `needs: answer <question>`. Approve a tool yourself only if it just reads (search, docs, list) and fits the task; anything that writes, deploys, deletes, spends money or touches data: ask the user. Answer a question from the project if you can, else ask the user. Resume with `delegate.py <agent> "<answer or: approved, continue>" --session <id> [--allow <server>/<tool>]`.
- Exit 5: no worker left. Do the task yourself and tell the user which agents are out and until when (the answer lists them).
- Exit 6 (kit newer than 1.1.0; 1.1.0 itself still exits 0 here, so always read the text after `--- review`): the worker is done, but the review did not run or did not finish, or there was no change to review; the text after `--- review` says why. If there is a change, call another reviewer (`auto "..." --role reviewer --diff`), resume it if it ends with `needs:`, or read the diff yourself. A review that ran keeps exit 0, whatever it found.
- Exit 2: another worker holds the write lock.

## 5. Handoff

- Start of a session: read `.handoff/STATE.md` if it exists.
- End of a session: update it (goal, decisions, next steps, touched files), short.
- If you skip a step or a worker call you announced, say so right away and note it in STATE.md.

## 6. Watching workers

- `uv run .claude/panel.py --overview`: text summary of agents, cooldowns, tier lists, recent calls.
- `uv run .claude/panel.py`: local page with a map of who calls which agent, the running workers and the open room; reorder the priority list per tier, and add a CLI the probe cannot find. It runs until stopped, so start it in its own window, not in the foreground.
- `uv run .claude/probe.py`: rescan the installed CLIs and their models (no AI call).

## 7. Room: agents that talk to each other (Windows)

Use a room when agents should discuss one goal instead of answering one brief. Kiro and agy are supported; each runs in its own real terminal window and they message each other. It opens windows and uses more quota than a delegate call, so open one only when the user asks for it or agrees.

1. `uv run .claude/room.py start "<goal>"` as a background command: it runs until the room is closed. Options: `--agents <a>,<b>` (default: every supported agent found), `--lead <a>`, `--writer <a>` (the one agent that may change files), `--max 20` (messages before the room pauses).
2. `uv run .claude/room.py wait`: exit 0 = it printed something to act on, 3 = nothing yet, call it again, 1 = no open room.
3. `uv run .claude/room.py send <agent> "<text>"` writes to an agent (`--from user` when you pass on the user's answer). `resume` allows more messages after a pause.
4. The lead's result arrives as `[<agent> -> orchestrator]`. Check its claims, then run `uv run .claude/room.py stop`, which closes the windows.

Agents are read-only unless `--writer`, and that one asks in its window each time. Never answer a permission question for the user: tell them which window asks. Facts the lead saves go to `.handoff/memory/` and later rooms see them.
