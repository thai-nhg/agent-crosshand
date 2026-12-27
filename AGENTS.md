# AGENTS.md

Shared context for every agent (Claude Code, Codex, Antigravity). Read this first.

## Project
Orchestration kit: Claude Code is the orchestrator and calls other agent CLIs as workers.
Agent/workflow instructions live in `crosshand/` (see its README).

## Setup
If the user asks to set up, install, or use this kit in a project, follow `SETUP.md`. The kit is also a uv tool: `uv tool install git+https://github.com/thai-nhg/agent-crosshand`, then `agent-crosshand install|upgrade|version`.

## Handoff rule
- Start of session: read `.handoff/STATE.md` if it exists (it is local and gitignored, so a fresh clone has none).
- End of session: update `.handoff/STATE.md` (goal, decisions, next steps, touched files). Keep it short.
- Workers are read-only unless the brief says otherwise.

## Dispatch (Claude Code = orchestrator)
Call workers directly via Bash (use run_in_background to run several in parallel):
`uv run scripts/delegate.py <auto|agy|codex|kiro|copilot|custom> "<brief>" [--write] [--model <id>] [--effort <lvl>] [--session <id>] [--role <name>] [--diff] [--json] [--timeout <s>] [--label <name>] [--gate] [--review [agent]] [--dry-run] [--fallback] [--on-fail keep|revert] [--allow <server/tool>]`
It prints only the answer and is read-only unless `--write`. Use it instead of wrapper subagents (~11k tokens of overhead each).
Always pass a short `--label` (same label for every call of one task; it is logged, so no secrets). After a `--write`, add `--gate` (runs `.claude/gate.txt`, e.g. the test command; exit 3 = check failed) and `--review` (a different agent reviews the diff read-only) instead of reading the diff yourself. `--dry-run` shows which agents auto would try, without an AI call. auto moves an agent that hit a quota/login error to the end of its list until the reset time the error named (else 30 min). A quota/login/missing/timeout error, or a brief that agent's CLI cannot take (too long, or changed by a `.cmd`), moves on to the next agent, whose brief says what the failed one did and which files it changed (`--on-fail revert` with `--write` puts them back first); a named agent does that only with `--fallback` (the role's tier list follows it). Exit code 5 = no worker left: do the task yourself and tell the user which agents are out and until when (the answer lists them). Exit code 6 = the worker is done, but the review did not run or did not finish, or there was no change to review: the text after `--- review` says why. If there is a change, call another reviewer (`auto "..." --role reviewer --diff`), resume it if it ends with `needs:`, or read the diff yourself. A review that ran keeps exit 0, whatever it found.
Workers keep their own skills and MCP tools and decide themselves when to use them. Exit code 4 = the worker stopped and waits: its answer ends with `needs: allow <server>/<tool>` (a tool headless mode could not approve) or `needs: answer <question>`, then `session: <id>`. Approve a tool yourself only if it just reads (search, docs, list) and fits the task; anything that writes, deploys, deletes, spends money or touches data: ask the user first. Answer a question yourself if the project or conversation has the answer, otherwise ask the user. Then resume: `delegate.py <agent> "<answer or: approved, continue>" --session <id> [--allow <server>/<tool>]`. Tools the user always allows for an agent live in agents.json `allow` (panel, Agents tab).
The answer ends with `session: <id>`: pass `--session <id>` for a follow-up in the same conversation (no re-reading the project); always by explicit id, since parallel runs share "latest". `--write` holds `.handoff/write.lock`, so a second writer fails fast. `--json` adds model, seconds, exit code and tokens; every call also appends that line to `.handoff/log.jsonl`. `--diff` leaves out secret-looking files (.env, keys, service-account JSON) and warns on stderr. Workers must cite file:line and how they checked; still verify each finding before acting on it.
`--role` points the worker at a role file in crosshand/ (installed projects: `.claude/crosshand/`; `--list-roles` prints them): orchestrator, requirement, architecture, reviewer, testing, backend-dotnet, frontend-react, database, workflow-feature, workflow-bugfix, workflow-code-review, workflow-cicd-review.
`auto` instead of an agent name picks one from the role's `tier:` (requirement/architecture = deep, others = standard; no role = standard), using this machine's priority list in `~/.agent-crosshand/agents.json`. On a quota/login error it moves to the next entry; the answer then ends with `agent: <name>` (also when `--fallback` moved on), use that name with `--session`. `uv run scripts/probe.py` rescans the installed CLIs and their models (no AI call). `uv run scripts/panel.py` opens a localhost page to watch running workers live (agent, role, task, elapsed; from `.handoff/running/`, no tokens), see agents and models, reorder the priority list, add an agent the probe cannot find, and read `.handoff/log.jsonl`. The user can type `/ach-overview` (text summary, no browser), `/ach-panel`, `/ach-probe` or `/ach-room <goal>` instead (Claude Code, from `.claude/commands/ach-*.md`); agy has `/ach overview` and Codex `$ach overview` from `.agents/skills/ach/`. To add a new CLI for the user: read its `--help`, find the headless prompt flag and a read-only flag, then add it in the panel (Agents tab) or under `custom` in agents.json.
Room (Windows only, kiro and agy for now): for work where agents should discuss with each other instead of answering one brief. Each runs in its own real terminal window and they message each other; the lead reports to `orchestrator` (you). Open one only when the user asks for it or agrees: it opens windows and costs more quota than a delegate call. `uv run scripts/room.py start "<goal>" [--agents <a>,<b>] [--lead <a>] [--writer <a>] [--max 20]` with run_in_background, then `room.py wait` (Bash timeout 600000; exit 0 = it printed something to act on, 3 = nothing yet, call it again, 1 = no open room), `room.py send <agent> "<text>"`, and `room.py stop` at the end. Agents are read-only; `--writer` lets one write, asking the user in its window each time. Never answer a permission question for the user: tell them which window asks. Lasting facts the lead saves go to `.handoff/memory/` and every later room sees them; the user can delete them in the panel (Room tab).

| Agent | CLI | Good for |
|---|---|---|
| `agy` | `agy -p` | architecture review, planning. Name exact files in the brief: directory exploration makes it run shell/MCP, which headless mode denies. `--model <id>` forces a model; on a quota error the script tries agy's first non-Gemini model (own quota, if the plan has one), then the next agent |
| `codex` | `codex exec` | diff review, code (when quota allows) |
| `kiro` | `kiro-cli chat --no-interactive` | codebase reading, specs, long tasks |
| `copilot` | `copilot -p -s` | quick lookups, explanations, small tests (`--write` unsupported) |

Rules:
- Small tasks: do them directly. Delegate heavy read/loop work or when an independent opinion is wanted.
- Brief = goal, relevant files, definition of done, "reply in <=15 lines".
- Only one worker may write files at a time, only if the brief says so; then check `git diff`.
- On quota/login error, report it and switch to another worker.
- If you skip a workflow step or a worker call you announced, say so in the reply right away and note it with the reason in `.handoff/STATE.md`.
- Workers cannot run build/test (read-only sandbox). Run the tests yourself and paste the command and the relevant output (pass/fail counts, errors) into the brief. To let a worker write test files, use `--write` and limit the brief to the test folder.
