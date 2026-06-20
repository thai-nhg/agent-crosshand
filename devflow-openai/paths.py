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
    4. Auto-detected sibling project near the kit root

    The target root is the folder where Git commands and project file reads run.
    """
    target = (
        cli_target
        or os.getenv("DEVFLOW_TARGET_ROOT")
        or os.getenv("DEVFLOW_TARGET_REPO_ROOT")
    )

    if not target:
        return discover_default_target_root()

    target_path = Path(target).resolve()

    if not target_path.exists():
        raise RuntimeError(f"Target root does not exist: {target_path}")

    if not target_path.is_dir():
        raise RuntimeError(f"Target root is not a folder: {target_path}")

    return target_path


def discover_default_target_root() -> Path:
    """
    Find a default target project when --target and env config are omitted.

    Preferred default:
    - exactly one project folder beside the kit root

    Fallback:
    - the kit root itself, if it looks like a project
    - exactly one project folder inside the kit root
    """
    kit_root = get_kit_root()
    sibling_candidates = find_project_candidates(kit_root.parent, excluded={kit_root})

    if len(sibling_candidates) == 1:
        return sibling_candidates[0]

    if len(sibling_candidates) > 1:
        aggregate_candidates = [
            candidate for candidate in sibling_candidates
            if not (candidate / ".git").exists() and has_child_git_repo(candidate)
        ]

        if len(aggregate_candidates) == 1:
            return aggregate_candidates[0]

        candidate_list = "\n".join(f"- {candidate}" for candidate in sibling_candidates)
        raise RuntimeError(
            "Target root is not set and multiple sibling projects were found. "
            "Pass --target <path> or set DEVFLOW_TARGET_ROOT in .env.\n"
            f"Candidates:\n{candidate_list}"
        )

    if looks_like_project_root(kit_root):
        return kit_root

    ignored_names = {"ai_orchestration", "devflow-openai"}
    candidates = find_project_candidates(
        kit_root,
        excluded={
            child.resolve()
            for child in kit_root.iterdir()
            if child.is_dir() and child.name.lower() in ignored_names
        },
    )

    if len(candidates) == 1:
        return candidates[0]

    if not candidates:
        raise RuntimeError(
            "Target root is not set and no default project was found. "
            "Pass --target <path> or set DEVFLOW_TARGET_ROOT in .env."
        )

    candidate_list = "\n".join(f"- {candidate}" for candidate in candidates)
    raise RuntimeError(
        "Target root is not set and multiple default projects were found. "
        "Pass --target <path> or set DEVFLOW_TARGET_ROOT in .env.\n"
        f"Candidates:\n{candidate_list}"
    )


def find_project_candidates(root: Path, excluded: set[Path]) -> list[Path]:
    """
    Return immediate child folders that look like user projects.
    """
    excluded_resolved = {path.resolve() for path in excluded}
    candidates: list[Path] = []

    for child in root.iterdir():
        child = child.resolve()

        if child in excluded_resolved or not child.is_dir():
            continue

        if child.name.startswith("."):
            continue

        if looks_like_project_root(child):
            candidates.append(child)

    return candidates


def looks_like_project_root(path: Path) -> bool:
    """
    Detect local project roots without requiring Git.

    This supports aggregate projects such as:
    PBMS/
      backend/.git
      frontend/.git
    """
    if (path / ".git").exists():
        return True

    marker_files = {
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "pom.xml",
        "build.gradle",
        "settings.gradle",
        "composer.json",
        "go.mod",
        "Cargo.toml",
        "README.md",
    }
    marker_dirs = {
        "agents",
        "skills",
        "agents-skills",
        "src",
        "backend",
        "frontend",
        "docs",
    }

    try:
        children = list(path.iterdir())
    except OSError:
        return False

    for child in children:
        name = child.name
        lower_name = name.lower()

        if child.is_file():
            if lower_name in marker_files:
                return True
            if lower_name.endswith((".sln", ".csproj", ".fsproj", ".vbproj")):
                return True

        if child.is_dir():
            if lower_name in marker_dirs:
                return True
            if is_git_root(child):
                return True

    return False


def is_git_root(path: Path) -> bool:
    """
    Git uses a .git directory for normal repos and a .git file for worktrees.
    """
    return (path / ".git").exists()


def has_child_git_repo(path: Path) -> bool:
    """
    Return True if an immediate child folder is a Git repository.
    """
    try:
        return any(child.is_dir() and is_git_root(child) for child in path.iterdir())
    except OSError:
        return False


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
