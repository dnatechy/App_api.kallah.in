## 2026-12-09 - Deployment Tracker

Before any migration, promotion or deployment, read [Deployment Tracker](<Deployment Tracker.md>) plus the existing context/handbook. Follow its current branch map, Tamil/Tanglish file impact approval, one promotion commit per repository and mandatory owner-output confirmation for each hosting/database/API/device layer. The owner authorized this documentation in DEV/TST/PRD only; this does not authorize feature promotion, runtime deployment, shared gateway/.env or Publish changes.

## Current API routing (2026-12-05)

Hosting_v01 is the common entry point. The child mapping is dev = Dev_v01, tst = Test_v01 and prd = prd_v01. Publish is the preserved legacy snapshot. This mapping supersedes older phase notes below. Production or hosting deployment still requires an explicit owner instruction.

# KALLAH API project instructions

Read `.ai/project.md`, `.ai/ChatGPTHandBook.md` and `.ai/docs/build/Commands.md` for current context and verification commands.

## User delivery rule 2 ? 2026-11-20

After implementing a requested change:

1. Update the existing project context/handbook with the problem, resulting behavior, affected files, API or cross-project dependencies, checks actually run and their results, and remaining work or limitations. Keep enough detail for a later ChatGPT/Codex session to continue without guessing.
2. Commit the task's code and documentation with a descriptive title and a body explaining why, what changed, validation, and deployment requirements.
3. Push the commit to the task's current authorized branch, unless the user explicitly asks to keep the work local or uncommitted.
4. Report the commit, branch, push result and meaningful verification in the response. Distinguish source push, hosting deployment, device installation and actual device acceptance.

Preserve unrelated local edits and exclude them from the task's commit.

## 2026-12-04 — Environment separation, phase 1

Owner-approved API environments: DEV = Dev_v01, TST = Test_v01, PRD = Publish.
Never edit/push/deploy/restart PRD, change PRD routing, credentials, data, R2 or
schema without explicit operation-specific owner approval. TST pull/push and
deployment mutations require explicit interactive yes; default is no. DEV
ordinary pull/push need no extra prompt. Structural changes and database
migrations still require prior approval in all environments. Reuse existing
files first; explain proposed new paths, purpose and dependencies before creation.
Do not bypass gates using raw Git, Passenger, cPanel, or environment variables.

Current live root stays untouched until phase 4. Test_v01 is a candidate, not
a deployed environment. Do not deploy the historical Dev_v01 scaffold or merge
it wholesale; reconcile with latest verified working API while preserving unique
work. Never copy production secrets or customer records into DEV/TST.

Use one private root .env by owner request, with isolated environment-specific
credentials; runtime mapping must fail closed and be verified before hosting
deployment. Never accept an arbitrary client header as authorization to choose a
database. Current DB defaults must be audited; do not assume the current live DB
is the one named PRD. Preserve existing production device/API contracts.

Maintain three APK/EXE release channels in R2. Promote selected features from DEV
to TST, then only tested releases to PRD with owner approval. Activation binds
the device to its verified environment; update notifications, artifacts, DB and
R2 retrieval must match that environment. Never publish a DEV/TST artifact or
notification to PRD. Actual activation/update routing is later-phase work.

## Isolated configuration candidate
For nested hosted checkouts, use scoped suffix keys from .env.example only; do not copy or print actual secrets. No legacy credential fallback for nested environments. DEV/TST must never publish a PRD release. The live root and existing legacy header routing remain unchanged until authorized migration. A common root .env is not a hard filesystem security boundary; restrict hosting access.
