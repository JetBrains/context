# Tools

## Code navigation (jbcontext)

Start local code discovery with `jbcontext explore`. Skip discovery if you already have the evidence or the task only concerns Git, builds or running tests.

Pass a focused question, task, symbol or repository-relative file path for a compact view (default 2000 tokens). Use `--at path:line[:column]` on a declaration, or include the column on a use site. A file gives an outline with member references. Add `--scope <path>` only when related code outside that path can be excluded, since follow-ups inherit it.

```bash
jbcontext explore "Where are failed HTTP requests retried?" --scope src/ --budget 1500
jbcontext explore RetryPolicy
jbcontext explore src/Client.kt
jbcontext explore --at src/Client.kt:42
```

Use the actual reference without brackets in the same worktree. For example, `[0249902a9c.4]` becomes `jbcontext expand 0249902a9c.4`. Choose only the follow-up you need.

- `jbcontext expand <ref> --budget 800` shows unseen lines. Expand again only if useful lines remain.
- For a declaration, run `jbcontext callers <ref>`, `jbcontext callees <ref>`, `jbcontext references <ref>`, `jbcontext implementations <ref>` or `jbcontext tests <ref>`.
- Check the path and signature when names collide. Treat partial or heuristic results as leads. Use exact search for exhaustive matches.
- After an edit or a stale reference, explore the target again. Use `jbcontext expand <ref> --repeat` after context loss. Reserve `--full` for a necessary complete range since it bypasses the budget.

Stop when the evidence is sufficient. Avoid reopening whole files or repeating the same query.

If the CLI lacks `explore` or cannot write its local cache, use `jbcontext search "<behavior>"` for discovery, then read the relevant lines. Narrow a retry with `jbcontext search -p <directory> "<behavior>"`.

## Subagent: `context_explorer`

Use the returned references yourself first. When delegation is authorized and the task spans several unresolved areas, give `context_explorer` a specific question, the worktree and any useful file:line locations or references. Skip delegation when a focused expansion will answer it.

- Spawn with `spawn_agent(agent_type="context_explorer", fork_turns="none", message="<intent>")`.
- Work on independent tasks while it runs. Use `wait_agent` for its report.
- Reuse the report's evidence. Expand a returned reference only for missing details.
