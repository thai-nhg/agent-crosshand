# AI Orchestration

This repository contains a portable OpenAI Agents-based orchestration kit for reviewing or operating on a target project.

## Structure

```text
AI Orchestration/
  AI_ORCHESTRATION/   Agent and workflow instructions
  devflow-openai/     Python runtime used to run the orchestrator
  .gitignore
  README.md
```

The orchestration kit and the target project can be different folders. The runtime reads instructions from `AI_ORCHESTRATION/` and runs project inspection tools against the resolved target root.

## Setup

From `devflow-openai/`:

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Edit `.env` and set:

```env
OPENAI_API_KEY=your_openai_api_key_here
DEVFLOW_MODEL=gpt-5.4-mini
```

`DEVFLOW_TARGET_ROOT` is required unless you pass `--target` for each run:

```env
DEVFLOW_TARGET_ROOT=<absolute-path-to-target-project>
```

## Running

Run with a direct prompt:

```powershell
python main.py --prompt "Review the current Git diff. Do not modify files. Return selected agents, execution order, and final verdict."
```

Start interactive mode:

```powershell
python main.py
```

Run against an explicit target project:

```powershell
python main.py --target "<absolute-path-to-target-project>" --prompt "Review the current Git diff. Do not modify files. Return selected agents, execution order, and final verdict."
```

Run from a task file:

```powershell
python main.py --task tasks\example.md
```

## Target Resolution

Target root priority:

1. `--target <path>`
2. `DEVFLOW_TARGET_ROOT` in `.env`
3. `DEVFLOW_TARGET_REPO_ROOT` in `.env` for backward compatibility

The runtime does not guess project folders. This keeps the kit portable and avoids accidentally inspecting the wrong workspace.

## Notes

- Review prompts should say whether file edits are allowed.
- Git inspection tools are read-only.
- Build and test tools are not exposed in the current read-only runtime.
- Keep `.env` private. It is ignored by Git.
