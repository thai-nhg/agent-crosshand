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

`DEVFLOW_TARGET_ROOT` is optional. Use it when you want to pin a default project:

```env
DEVFLOW_TARGET_ROOT=D:\Path\To\Your\Project
```

## Running

Run with a direct prompt:

```powershell
python main.py --prompt "Review the current Git diff. Do not modify files. Return selected agents, execution order, and final verdict."
```

Run against an explicit target project:

```powershell
python main.py --target "D:\Path\To\Your\Project" --prompt "Review the current Git diff. Do not modify files. Return selected agents, execution order, and final verdict."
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
4. Auto-detected nearby project folder

Auto-detection is name-neutral. It does not require a specific project name and does not require the project root itself to be a Git repository.

Supported aggregate layout:

```text
Workspace/
  AI Orchestration/
    AI_ORCHESTRATION/
    devflow-openai/
  Some Project/
    backend/    Git repo
    frontend/   Git repo
```

In this layout, the detected target is `Some Project/`. Git tools then inspect direct child repositories such as `backend/` and `frontend/`.

If multiple nearby projects match, pass `--target` or set `DEVFLOW_TARGET_ROOT` to avoid ambiguous behavior.

## Notes

- Review prompts should say whether file edits are allowed.
- Git inspection tools are read-only.
- Build and test tools may create artifacts, so the orchestrator only runs them when explicitly requested.
- Keep `.env` private. It is ignored by Git.
