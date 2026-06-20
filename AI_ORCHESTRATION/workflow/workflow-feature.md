---
name: workflow-feature
description: Use this workflow to implement a new feature safely from requirement clarification through architecture planning, implementation, testing, review, and final verification.
tools: Read, Write, Edit, Bash, Glob, Grep
---

# Feature Workflow

## Purpose
Use this workflow when adding a new feature or expanding existing behavior.

The goal is to prevent jumping directly into code before the requirement, architecture, data impact, and tests are clear.

## Agent Sequence
Default sequence:

```text
1. Requirement Agent
2. Architecture Agent
3. Database Agent, Backend Agent, and/or Frontend Agent
4. Testing Agent
5. Reviewer Agent
6. Orchestrator final summary
```

## Step 1: Requirement Analysis
Use: `core/requirement-agent.md`

Required output:
- Requirement summary.
- Functional requirements.
- Business rules.
- Edge cases.
- Acceptance criteria.
- Open questions.

Stop if the acceptance criteria are not testable.

## Step 2: Architecture Planning
Use: `core/architecture-agent.md`

Required output:
- Proposed flow.
- Affected layers.
- Affected files.
- API contract impact.
- Database impact.
- Validation and error handling plan.
- Testing strategy.

Stop if the architecture requires broad refactoring outside the task scope.

## Step 3: Implementation Routing
Choose only the needed specialist agents:

| Feature touches | Use |
|---|---|
| ASP.NET Core API, service, repository | `back-end/backend-dotnet-agent.md` |
| Entities, EF Core config, migration, seed | `database/database-agent.md` |
| React UI, forms, API call | `front-end/frontend-react-agent.md` |

Implementation rules:
- Keep changes minimal and reviewable.
- Do not change unrelated files.
- Do not silently change business rules.
- Return full changed file contents when implementation is requested.

## Step 4: Testing
Use: `core/testing-agent.md`

Required output:
- Unit tests.
- Integration tests.
- UI/manual tests if relevant.
- Edge cases.
- Regression risks.
- Verification commands.

## Step 5: Code Review
Use: `core/reviewer-agent.md`

Required output:
- Overall verdict.
- Critical/major/minor issues.
- Missing tests.
- Security concerns.
- Final recommendation.

## Step 6: Final Verification
Run or suggest:

```bash
git diff
dotnet build
dotnet test
npm run build
docker compose config
```

Use only commands relevant to the project.

## Final Output Format
```md
## Feature Summary

## Agents Used

## Files Changed

## Acceptance Criteria Status

## Verification Results

## Risks

## Rollback Plan

## Commit Message Suggestion
```

## Commit Message Format
Use a professional conventional style:

```text
feat: add <short feature description>
```
