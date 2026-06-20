import os
from pathlib import Path


def get_runtime_root() -> Path:
    """
    Return the folder that contains the Python runtime files.

    Expected location:
    <kit_root>/devflow-openai/
    """
    return Path(__file__).resolve().parent


def get_kit_root() -> Path:
    """
    Return the root folder of the AI orchestration kit.

    Expected structure:
    <kit_root>/
      AI_ORCHESTRATION/
      devflow-openai/
    """
    runtime_root = get_runtime_root()
    kit_root = runtime_root.parent.resolve()

    agent_kit_root = kit_root / "AI_ORCHESTRATION"

    if not agent_kit_root.exists():
        raise RuntimeError(
            "Cannot find AI_ORCHESTRATION folder. "
            f"Expected path: {agent_kit_root}"
        )

    if not agent_kit_root.is_dir():
        raise RuntimeError(
            f"AI_ORCHESTRATION exists but is not a folder: {agent_kit_root}"
        )

    return kit_root


def get_agent_kit_root() -> Path:
    """
    Return the folder that contains agent and workflow Markdown files.

    Expected location:
    <kit_root>/AI_ORCHESTRATION/
    """
    return get_kit_root() / "AI_ORCHESTRATION"


def get_target_root(cli_target: str | None = None) -> Path:
    """
    Return the target project/workspace root.

    Priority:
    1. CLI --target argument
    2. DEVFLOW_TARGET_ROOT environment variable
    3. DEVFLOW_TARGET_REPO_ROOT environment variable, kept for backward compatibility

    The target root is the folder where Git commands and project file reads run.
    """
    target = (
        cli_target
        or os.getenv("DEVFLOW_TARGET_ROOT")
        or os.getenv("DEVFLOW_TARGET_REPO_ROOT")
    )

    if not target:
        raise RuntimeError(
            "Target root is not set. "
            "Pass --target <path> or set DEVFLOW_TARGET_ROOT in .env."
        )

    target_path = Path(target).resolve()

    if not target_path.exists():
        raise RuntimeError(f"Target root does not exist: {target_path}")

    if not target_path.is_dir():
        raise RuntimeError(f"Target root is not a folder: {target_path}")

    return target_path


def get_model_name() -> str:
    """
    Return the model name used by agents.
    """
    return os.getenv("DEVFLOW_MODEL", "gpt-4.1-mini")


def ensure_inside_root(root: Path, target: Path) -> None:
    """
    Prevent path traversal.

    Allows:
    - the root itself
    - files/folders inside the root

    Rejects:
    - paths outside the root
    """
    root = root.resolve()
    target = target.resolve()

    if target == root:
        return

    try:
        target.relative_to(root)
    except ValueError as exc:
        raise RuntimeError(f"Refusing to access path outside root: {target}") from exc


def resolve_kit_relative_path(relative_path: str) -> Path:
    """
    Resolve a path relative to the kit root.

    Examples:
    AI_ORCHESTRATION/core/orchestrator.md
    README.md
    tasks/example-task.md
    """
    kit_root = get_kit_root()
    target = (kit_root / relative_path).resolve()

    ensure_inside_root(kit_root, target)

    return target


def resolve_task_path(task_path: str) -> Path:
    """
    Resolve a task file path.

    Supported forms:
    - absolute path
    - path relative to kit root
    - short filename inside <kit_root>/tasks/
    """
    raw_path = Path(task_path)

    if raw_path.is_absolute():
        target = raw_path.resolve()

        if not target.exists():
            raise FileNotFoundError(f"Task file not found: {target}")

        if not target.is_file():
            raise RuntimeError(f"Task path is not a file: {target}")

        return target

    kit_root = get_kit_root()

    direct = (kit_root / task_path).resolve()
    if direct.exists():
        ensure_inside_root(kit_root, direct)

        if not direct.is_file():
            raise RuntimeError(f"Task path is not a file: {direct}")

        return direct

    under_tasks = (kit_root / "tasks" / task_path).resolve()
    if under_tasks.exists():
        ensure_inside_root(kit_root, under_tasks)

        if not under_tasks.is_file():
            raise RuntimeError(f"Task path is not a file: {under_tasks}")

        return under_tasks

    raise FileNotFoundError(
        "Task file not found. Tried:\n"
        f"- {direct}\n"
        f"- {under_tasks}"
    )


def read_text_file(path: Path) -> str:
    """
    Read a text file using UTF-8 with replacement for invalid characters.
    """
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    if not path.is_file():
        raise RuntimeError(f"Not a file: {path}")

    return path.read_text(encoding="utf-8", errors="replace")
