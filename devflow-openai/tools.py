import subprocess
from pathlib import Path

from agents import function_tool

from paths import (
    ensure_inside_root,
    get_agent_kit_root,
    get_target_root,
    read_text_file,
)


def run_command_in_target(args: list[str], timeout_seconds: int = 120) -> str:
    """
    Run a command in the target root.

    Most default commands should be inspection-oriented.
    Build/test commands may still create artifacts depending on the target project.
    """
    target_root = get_target_root()

    completed = subprocess.run(
        args,
        cwd=target_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds,
        shell=False,
    )

    output: list[str] = []
    output.append(f"$ {' '.join(args)}")
    output.append(f"Working directory: {target_root}")
    output.append(f"Exit code: {completed.returncode}")

    if completed.stdout.strip():
        output.append("\nSTDOUT:")
        output.append(completed.stdout.strip())

    if completed.stderr.strip():
        output.append("\nSTDERR:")
        output.append(completed.stderr.strip())

    return "\n".join(output)


def run_command(args: list[str], cwd: Path, timeout_seconds: int = 120) -> str:
    """
    Run a command in a specific folder and return a formatted transcript.
    """
    completed = subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds,
        shell=False,
    )

    output: list[str] = []
    output.append(f"$ {' '.join(args)}")
    output.append(f"Working directory: {cwd}")
    output.append(f"Exit code: {completed.returncode}")

    if completed.stdout.strip():
        output.append("\nSTDOUT:")
        output.append(completed.stdout.strip())

    if completed.stderr.strip():
        output.append("\nSTDERR:")
        output.append(completed.stderr.strip())

    return "\n".join(output)


def find_git_roots(target_root: Path) -> list[Path]:
    """
    Return Git repositories to inspect for a target root.

    If the target root is an aggregate project without its own .git folder,
    inspect immediate child repositories such as backend/ and frontend/.
    """
    if (target_root / ".git").exists():
        return [target_root]

    repos = [
        child.resolve()
        for child in target_root.iterdir()
        if child.is_dir() and (child / ".git").exists()
    ]

    return repos


def run_git_command_in_target(args: list[str], timeout_seconds: int = 120) -> str:
    """
    Run a Git command in the target root or each immediate child Git repo.
    """
    target_root = get_target_root()
    git_roots = find_git_roots(target_root)

    if not git_roots:
        return run_command(args, target_root, timeout_seconds=timeout_seconds)

    outputs = [
        run_command(args, git_root, timeout_seconds=timeout_seconds)
        for git_root in git_roots
    ]

    return "\n\n---\n\n".join(outputs)


@function_tool
def get_git_status() -> str:
    """
    Return current Git status from the target root.
    """
    return run_git_command_in_target(["git", "status", "--short"])


@function_tool
def get_git_diff() -> str:
    """
    Return unstaged Git diff from the target root.
    """
    return run_git_command_in_target(["git", "diff"], timeout_seconds=180)


@function_tool
def get_git_diff_staged() -> str:
    """
    Return staged Git diff from the target root.
    """
    return run_git_command_in_target(["git", "diff", "--staged"], timeout_seconds=180)


@function_tool
def get_changed_files() -> str:
    """
    Return changed files from the target root.
    """
    return run_git_command_in_target(["git", "status", "--short"])


@function_tool
def run_dotnet_build() -> str:
    """
    Run dotnet build in the target root.

    Warning:
    This may create build artifacts such as bin/ and obj/.
    """
    return run_command_in_target(["dotnet", "build"], timeout_seconds=300)


@function_tool
def run_dotnet_test() -> str:
    """
    Run dotnet test in the target root.

    Warning:
    This may create test/build artifacts depending on the project.
    """
    return run_command_in_target(["dotnet", "test"], timeout_seconds=300)


@function_tool
def run_npm_build() -> str:
    """
    Run npm build in a common frontend folder if it exists.

    Warning:
    This may create frontend build artifacts.
    """
    target_root = get_target_root()
    frontend_root = target_root / "src" / "frontend"

    if not frontend_root.exists():
        return f"Frontend folder not found: {frontend_root}. Skipping npm build."

    completed = subprocess.run(
        ["npm", "run", "build"],
        cwd=frontend_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        shell=False,
    )

    output: list[str] = []
    output.append("$ npm run build")
    output.append(f"Working directory: {frontend_root}")
    output.append(f"Exit code: {completed.returncode}")

    if completed.stdout.strip():
        output.append("\nSTDOUT:")
        output.append(completed.stdout.strip())

    if completed.stderr.strip():
        output.append("\nSTDERR:")
        output.append(completed.stderr.strip())

    return "\n".join(output)


@function_tool
def read_agent_kit_file(relative_path: str) -> str:
    """
    Read a Markdown instruction file from AI_ORCHESTRATION.

    Path is relative to the AI_ORCHESTRATION folder.

    Examples:
    core/orchestrator.md
    core/reviewer-agent.md
    workflow/workflow-code-review.md
    """
    agent_kit_root = get_agent_kit_root()
    target = (agent_kit_root / relative_path).resolve()

    ensure_inside_root(agent_kit_root, target)

    if not target.exists():
        return f"File not found in AI_ORCHESTRATION: {relative_path}"

    if not target.is_file():
        return f"Not a file in AI_ORCHESTRATION: {relative_path}"

    return read_text_file(target)


@function_tool
def read_target_file(relative_path: str) -> str:
    """
    Read a text file from the target root.

    Path is relative to DEVFLOW_TARGET_ROOT or --target.

    Examples:
    README.md
    src/backend/Example.cs
    src/frontend/src/App.tsx
    """
    target_root = get_target_root()
    target = (target_root / relative_path).resolve()

    ensure_inside_root(target_root, target)

    if not target.exists():
        return f"File not found in target root: {relative_path}"

    if not target.is_file():
        return f"Not a file in target root: {relative_path}"

    return target.read_text(encoding="utf-8", errors="replace")
