---
name: context-search
description: "Locate and understand local code by task, behavior, symbol, file or source position. Follow callers, implementations and tests with jbcontext."
argument-hint: query
---

# Navigate local code

Start with one `jbcontext explore` query focused on what you need to learn. Include known names in a description of behavior. If you already know the target, go straight to its symbol, file outline or source location.

```bash
jbcontext explore "Where are failed HTTP requests retried?" --scope src/ --budget 1500
jbcontext explore RetryPolicy
jbcontext explore src/Client.kt
jbcontext explore --at src/Client.kt:42
```

Use a repository-relative path. The default response budget is 2000 tokens. Scope is optional and carries through to related results, so omit it when you need callers or tests across directories.

Use the actual reference without brackets in the same worktree. For example, `[0249902a9c.4]` becomes `jbcontext expand 0249902a9c.4`. Choose only the follow-up you need.

- `jbcontext expand <ref> --budget 800` shows unseen lines. Expand again only if useful lines remain.
- For a declaration, run `jbcontext callers <ref>`, `jbcontext callees <ref>`, `jbcontext references <ref>`, `jbcontext implementations <ref>` or `jbcontext tests <ref>`.
- Check the path and signature when names collide. Treat partial or heuristic results as leads. Use exact search for exhaustive matches.
- After an edit or a stale reference, explore the target again. Use `jbcontext expand <ref> --repeat` after context loss. Reserve `--full` for a necessary complete range since it bypasses the budget.

Stop when the evidence is sufficient. Avoid reopening whole files or repeating the same query.

If the CLI lacks `explore` or cannot write its local cache, use `jbcontext search "<behavior>"` for discovery, then read the relevant lines. Narrow a retry with `jbcontext search -p <directory> "<behavior>"`. For similar snippets, use `jbcontext search "<code snippet>"`. For other repositories, use the multi-repo search workflow.
