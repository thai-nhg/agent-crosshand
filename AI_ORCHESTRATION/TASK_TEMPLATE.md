# Task Title

## Problem

Describe the feature, bug, or review request.

## Context

Project:
Module:
Current behavior:
Expected behavior:

## Scope

In scope:
- 

Out of scope:
- 

## Acceptance Criteria

- [ ] 
- [ ] 
- [ ] 

## Required Workflow

Use:

- `workflow/workflow-feature.md`
- or `workflow/workflow-bugfix.md`
- or `workflow/workflow-code-review.md`
- or `workflow/workflow-cicd-review.md`

## Required Agents

- `core/orchestrator.md`
- `core/requirement-agent.md`
- `core/architecture-agent.md`
- `back-end/backend-dotnet-agent.md`
- `database/database-agent.md`
- `core/testing-agent.md`
- `core/reviewer-agent.md`

## Constraints

- Do not refactor unrelated files.
- Do not change database schema unless required.
- Do not invent missing business rules.
- List assumptions clearly.
- List affected files before implementation.

## Verification Commands

```bash
git diff
dotnet build
dotnet test
npm run build