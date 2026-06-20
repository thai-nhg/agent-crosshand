---
name: workflow-bugfix
description: Use this workflow to investigate, reproduce, fix, test, and review bugs with minimal scope and clear regression coverage.
tools: Read, Write, Edit, Bash, Glob, Grep
---

# Bugfix Workflow

## Purpose
Use this workflow when behavior is broken, inconsistent, or different from the requirement.

The goal is to identify the root cause before changing code and to prevent unrelated refactors.

## Agent Sequence
Default sequence:

```text
1. Orchestrator classifies the bug
2. Requirement Agent if expected behavior is unclear
3. Architecture Agent if root cause crosses layers
4. Specialist Agent for the affected layer
5. Testing Agent for regression cases
6. Reviewer Agent for final diff
```

## Step 1: Bug Intake
Collect:
- Actual behavior.
- Expected behavior.
- Steps to reproduce.
- Environment.
- Error message/logs/screenshots.
- Recently changed files if known.

If expected behavior is unclear, use `core/requirement-agent.md` first.

## Step 2: Reproduce Or Narrow Down
Try to identify:
- Is it frontend, backend, database, config, Docker, or CI/CD?
- Is it deterministic or intermittent?
- Does it happen for all users/data or only specific cases?
- Is it caused by data, validation, state, or integration?

## Step 3: Root Cause Analysis
Use the relevant agent:

| Symptom | Agent |
|---|---|
| API returns wrong data/status | `back-end/backend-dotnet-agent.md` |
| UI sends wrong request or displays wrong state | `front-end/frontend-react-agent.md` |
| Data constraint/migration/seed issue | `database/database-agent.md` |
| Cross-layer design issue | `core/architecture-agent.md` |
| Pipeline/build/deploy issue | `workflow/workflow-cicd-review.md` |

## Step 4: Minimal Fix
Rules:
- Fix the root cause, not only the symptom.
- Keep the change as small as possible.
- Avoid unrelated formatting or refactoring.
- Preserve existing behavior unless the bug requires changing it.
- Document assumptions if logs/context are incomplete.

## Step 5: Regression Testing
Use `core/testing-agent.md`.

Required tests:
- One test or manual case that fails before the fix.
- One test or manual case that passes after the fix.
- Edge case around the bug condition.

## Step 6: Review
Use `core/reviewer-agent.md`.

Review focus:
- Does the fix match the root cause?
- Are unrelated changes avoided?
- Is a regression case included?
- Could the fix break existing behavior?

## Verification Commands
Use as relevant:

```bash
git diff
dotnet build
dotnet test
npm run build
docker compose up -d
```

## Final Output Format
```md
## Bug Summary

## Root Cause

## Fix Summary

## Files Changed

## Regression Tests

## Verification Results

## Risks

## Commit Message Suggestion
```

## Commit Message Format
```text
fix: correct <short bug description>
```
