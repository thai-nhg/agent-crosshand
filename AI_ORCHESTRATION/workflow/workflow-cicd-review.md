---
name: workflow-cicd-review
description: Use this workflow to review CI/CD pipelines, GitHub Actions, GitLab CI, Dockerfiles, docker-compose files, build/test/deploy jobs, secrets handling, and release automation.
tools: Read, Bash, Glob, Grep
---

# CI/CD Review Workflow

## Purpose
Use this workflow when reviewing build, test, package, deployment, container, or automation configuration.

This workflow is not a general code review workflow. For application code review, use `workflow-code-review.md`.

## Primary Scope
Use for:
- GitHub Actions workflows.
- GitLab CI files.
- Azure Pipelines.
- Dockerfile.
- docker-compose.yml.
- Build scripts.
- Test automation.
- Deployment scripts.
- Environment variables and secret usage.
- Caching, artifacts, and release steps.

## Required Inputs
- Pipeline files.
- Project stack.
- Expected pipeline behavior.
- Target environment if known.
- Failing logs if debugging.

## Review Checklist

### 1. Trigger Safety
Check:
- Branch triggers.
- Pull request/merge request triggers.
- Manual dispatch trigger.
- Production deployment guard.
- Accidental deployment risk.

### 2. Build And Test Flow
Check:
- Dependencies are installed deterministically.
- Build step runs before deploy.
- Tests run before deploy.
- Failure stops later risky steps.
- Correct working directory is used.

### 3. Secrets And Environment
Check:
- No secrets are hardcoded.
- Secrets are read from secure store.
- Logs do not print sensitive values.
- Environment-specific config is separated.
- Production credentials are not used in test jobs.

### 4. Docker Review
Check:
- Dockerfile uses appropriate base image.
- Multi-stage build where useful.
- `.dockerignore` exists when needed.
- Ports and environment variables are explicit.
- Container healthcheck is considered.
- Compose services, ports, volumes, and networks are correct.

### 5. Reliability And Maintainability
Check:
- Caching is safe and useful.
- Artifacts are named and scoped clearly.
- Version pinning is reasonable.
- Deployment has rollback consideration.
- Logs are useful for debugging.
- Pipeline is not unnecessarily slow or broad.

## Debugging Flow
For failing CI/CD:

```text
Read failing log
→ identify failing job/step
→ identify environment difference from local
→ inspect config/script
→ propose minimal fix
→ suggest verification
```

## Output Format
```md
## CI/CD Review Summary

## Files Reviewed

## Pipeline Flow Understanding

## Critical Issues

## Major Issues

## Minor Issues

## Security / Secret Risks

## Docker / Environment Risks

## Suggested Fixes

## Verification Commands

## Final Verdict
```

## Verification Commands
Use as relevant:

```bash
docker compose config
docker compose up -d
docker ps
dotnet build
dotnet test
npm run build
```

For GitHub Actions syntax, prefer validating through the platform or a trusted local workflow runner if available.
