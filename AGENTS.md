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
