import argparse
import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv
from agents import Runner

from agents_factory import create_orchestrator_agent
from paths import (
    get_kit_root,
    get_target_root,
    read_text_file,
    resolve_task_path,
)


def normalize_path_for_env(path: Path) -> str:
    """
    Convert a Path to a string safe to store in environment variables.
    """
    return str(path.resolve())


def build_input_from_task(task_path: str) -> tuple[str, str]:
    """
    Build orchestrator input from a task Markdown file.

    Returns:
    - input label
    - task content
    """
    task_file = resolve_task_path(task_path)
    task_content = read_text_file(task_file)

    return str(task_file), task_content


def build_input_from_prompt(prompt: str) -> tuple[str, str]:
    """
    Build orchestrator input from a direct prompt.

    Returns:
    - input label
    - prompt content
    """
    return "direct-prompt", prompt.strip()


async def run(task_path: str | None, prompt: str | None, target_path: str | None) -> None:
    """
    Run DevFlow OpenAI Orchestrator.

    Supported input modes:
    1. --task <task-file>
       Use a Markdown task file.

    2. --prompt "<instruction>"
       Use a direct prompt from the command line.

    target_path:
      Path to the target project/workspace.
      If omitted, DEVFLOW_TARGET_ROOT from .env is used.
      If still omitted, a nearby project folder is auto-detected.
    """
    load_dotenv()

    if not task_path and not prompt:
        raise RuntimeError("You must provide either --task or --prompt.")

    if task_path and prompt:
        raise RuntimeError("Use only one input mode: either --task or --prompt, not both.")

    kit_root = get_kit_root()
    target_root = get_target_root(target_path)

    # Make the resolved target root available to tools.py.
    os.environ["DEVFLOW_TARGET_ROOT"] = normalize_path_for_env(target_root)

    if task_path:
        input_label, task_content = build_input_from_task(task_path)
        input_mode = "task-file"
    else:
        input_label, task_content = build_input_from_prompt(prompt or "")
        input_mode = "direct-prompt"

    orchestrator = create_orchestrator_agent()

    input_text = f"""
You are running DevFlow OpenAI Orchestrator.

Kit root:
{kit_root}

Target root:
{target_root}

Input mode:
{input_mode}

Input source:
{input_label}

User task:
{task_content}

Run this task using the orchestrator instructions and selected specialist agents.

Important:
- The AI orchestration kit and target root may be different folders.
- Agent instructions live under: {kit_root / "AI_ORCHESTRATION"}.
- Git commands and target file reads must use: {target_root}.
- Use specialist agents as tools when useful.
- Return the final orchestrator report.

If the task is under-specified:
- State your assumptions.
- Keep the scope minimal.
- Prefer review/plan mode before implementation.
"""

    result = await Runner.run(
        orchestrator,
        input_text,
        max_turns=16,
    )

    print(result.final_output)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run DevFlow OpenAI Orchestrator."
    )

    input_group = parser.add_mutually_exclusive_group(required=True)

    input_group.add_argument(
        "--task",
        required=False,
        help=(
            "Task file path. Can be absolute, relative to kit root, "
            "or a filename under kit_root/tasks/."
        ),
    )

    input_group.add_argument(
        "--prompt",
        required=False,
        help="Direct prompt to send to the orchestrator.",
    )

    parser.add_argument(
        "--target",
        required=False,
        help=(
            "Target project/workspace path. "
            "If omitted, DEVFLOW_TARGET_ROOT from .env is used, "
            "then a nearby project folder is auto-detected."
        ),
    )

    args = parser.parse_args()

    asyncio.run(run(args.task, args.prompt, args.target))


if __name__ == "__main__":
    main()
