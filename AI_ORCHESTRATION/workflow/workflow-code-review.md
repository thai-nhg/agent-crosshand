---
name: workflow-code-review
description: Use this workflow to review code changes before commit, merge, or release, independent of whether the hosting platform calls it PR, MR, or another review process.
tools: read_target_file, get_git_status, get_changed_files, get_git_diff, get_git_diff_staged, run_reviewer_agent, run_testing_agent
---

# Code Review Workflow

## Purpose
Use this workflow for pre-merge or pre-commit code review.

This workflow is platform-neutral. It applies to GitHub Pull Requests, GitLab Merge Requests, local commits, or any review of a `git diff`.

## Difference From CI/CD Review
Use this workflow for:
- Code correctness.
- Scope control.
- Architecture boundaries.
- Requirement matching.
- Tests.
- Maintainability.

Use `workflow/workflow-cicd-review.md` for:
- Pipeline YAML.
- Dockerfile.
- Build/test/deploy jobs.
- Secrets and environment variables.
- Release/deployment automation.

## Required Inputs
- Requirement, issue, or task description.
- `git diff` or changed files.
- Test/build results if available.
- Relevant architecture or SRS rule.

## Agent Sequence
```text
1. Orchestrator summarizes the task and changed files
2. Reviewer Agent reviews the diff
3. Testing Agent identifies missing tests and risky untested paths
4. Orchestrator merges findings
5. Orchestrator gives final decision
```

## Review Steps

### Step 1: Scope Match
Check:
- Do changed files match the task?
- Are unrelated changes included?
- Is the diff too large for the stated task?

### Step 2: Requirement Match
Check:
- Does implementation satisfy acceptance criteria?
- Are invalid cases handled?
- Are edge cases considered?

### Step 3: Architecture Review
Check:
- Controllers remain thin.
- Services hold business rules.
- Repositories handle persistence only.
- DbContext/EF Core does not leak into inappropriate layers.
- Frontend does not become the only place enforcing backend business rules.

### Step 4: Test Review
Check:
- New behavior has tests or clear manual verification.
- Bugfix has regression case.
- Important business rule has unit/integration coverage.

### Step 5: Risk Review
Check:
- Security/authorization.
- Data integrity.
- Breaking API changes.
- Migration risks.
- Error handling.

## Final Verdict Options
- Approve.
- Approve with comments.
- Request changes.

## Output Format
```md
## Review Summary

## Changed Files

## Requirement Match

## Scope Issues

## Critical Issues

## Major Issues

## Minor Issues

## Missing Tests

## Suggested Fixes

## Final Verdict
```

## Verification Commands
```bash
git diff --stat
git diff
dotnet build
dotnet test
npm run build
```

Use only commands relevant to the repo.
