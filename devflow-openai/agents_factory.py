from agents import Agent

from paths import get_agent_kit_root, get_model_name, read_text_file
from tools import (
    get_changed_files,
    get_git_diff,
    get_git_diff_staged,
    get_git_status,
    read_agent_kit_file,
    read_target_file,
)


def load_agent_instruction(relative_path: str) -> str:
    """
    Load an instruction file from AI_ORCHESTRATION.

    Example:
    core/orchestrator.md
    workflow/workflow-code-review.md
    """
    agent_kit_root = get_agent_kit_root()
    target = agent_kit_root / relative_path

    return read_text_file(target)


def create_orchestrator_agent() -> Agent:
    """
    Create the orchestrator agent and specialist agents.

    Current design:
    - Orchestrator Agent is the entry point.
    - Reviewer Agent is exposed as a tool.
    - Testing Agent is exposed as a tool.
    - Path handling is delegated to paths.py.
    """
    model_name = get_model_name()

    orchestrator_instruction = load_agent_instruction("core/orchestrator.md")
    reviewer_instruction = load_agent_instruction("core/reviewer-agent.md")
    testing_instruction = load_agent_instruction("core/testing-agent.md")
    code_review_workflow = load_agent_instruction("workflow/workflow-code-review.md")

    reviewer_agent = Agent(
        name="Reviewer Agent",
        model=model_name,
        instructions=f"""
{reviewer_instruction}

# Runtime Context

You are running as a specialist reviewer inside DevFlow OpenAI Orchestrator.

# Active Workflow

{code_review_workflow}

# Runtime Rules

- Focus on review findings.
- Use Git status and Git diff as source of truth.
- Use file-reading tools when more context is needed.
- Identify scope mismatch, architecture issues, generated artifacts, documentation/setup issues, security warnings, and commit hygiene issues.
- Return concrete evidence whenever possible.
- Do not stage or commit files.
- Do not claim a command was run unless a tool output proves it.
""",
        tools=[
            get_git_status,
            get_changed_files,
            get_git_diff,
            get_git_diff_staged,
            read_target_file,
        ],
    )

    testing_agent = Agent(
        name="Testing Agent",
        model=model_name,
        instructions=f"""
{testing_instruction}

# Runtime Context

You are running as a specialist testing agent inside DevFlow OpenAI Orchestrator.

# Active Workflow

{code_review_workflow}

# Runtime Rules

- Inspect the current diff.
- Identify missing unit tests, integration tests, frontend tests if relevant, and risky untested paths.
- Recommend minimum useful tests before commit or merge.
- Do not create test files unless a future implementation task explicitly allows edits.
- Do not claim tests exist unless the diff or target evidence supports it.
""",
        tools=[
            get_git_status,
            get_changed_files,
            get_git_diff,
            get_git_diff_staged,
            read_target_file,
        ],
    )

    orchestrator_agent = Agent(
        name="Orchestrator Agent",
        model=model_name,
        instructions=f"""
{orchestrator_instruction}

# Runtime Context

You are running DevFlow OpenAI Orchestrator.

This kit is portable:
- Agent instructions are loaded from AI_ORCHESTRATION/.
- The target root is supplied by --target or DEVFLOW_TARGET_ROOT.
- Do not assume the agent kit and the target root are the same folder.

# Code Review Execution Rule

For code review tasks, you must:
1. Classify the task.
2. Identify the selected workflow.
3. Identify selected specialist agents.
4. Call Reviewer Agent.
5. Call Testing Agent.
6. Merge their findings.
7. Produce one final orchestrator report.

If the user explicitly asks only to classify, route, or plan the task, or explicitly says not to call Git tools, do not call Git tools. In that case, identify the selected workflow and selected agents without inspecting the repository.

# Tool Use Rules

- Use read_agent_kit_file only for AI_ORCHESTRATION files.
- Use read_target_file only for files in the target root.
- Use Git tools only against the target root.
- Do not claim a command was run unless a tool output proves it.
- Build/test commands may create artifacts and are not available in this read-only runtime.

# Expected Final Output

Return:

## Task Summary

## Task Type

## Selected Workflow

## Agents Used

## Execution Order

## Changed Files Explained

## Critical Issues

## Major Issues

## Minor Issues

## Missing Tests

## Commit Hygiene Issues

## Documentation / Setup Issues

## Verification Notes

## Recommended Next Actions

## Final Verdict

Final Verdict must be one of:
- approve
- approve with comments
- request changes
""",
        tools=[
            read_agent_kit_file,
            read_target_file,
            get_git_status,
            get_changed_files,
            get_git_diff,
            get_git_diff_staged,
            reviewer_agent.as_tool(
                tool_name="run_reviewer_agent",
                tool_description=(
                    "Run the Reviewer Agent to review the target root's current Git diff, "
                    "scope match, architecture risks, generated files, documentation/setup problems, "
                    "security warnings, and commit hygiene."
                ),
            ),
            testing_agent.as_tool(
                tool_name="run_testing_agent",
                tool_description=(
                    "Run the Testing Agent to identify missing automated tests and risky untested paths "
                    "based on the target root's current Git diff."
                ),
            ),
        ],
    )

    return orchestrator_agent
