---
name: context-research
context: fork
agent: Explore
argument-hint: query
description: "Trace a feature or behavior through local code and report the evidence using jbcontext."
---

Research $ARGUMENTS. Start with one focused `jbcontext explore "<question>"` in the checkout. For a known entry point, pass a symbol, file path or `--at path:line[:column]` directly. If you need to narrow discovery, `--scope <path>` also limits subsequent graph queries.

Use the actual reference without brackets in the same worktree. For example, `[0249902a9c.4]` becomes `jbcontext expand 0249902a9c.4`. Choose only the follow-up you need.

- `jbcontext expand <ref> --budget 800` shows unseen lines. Expand again only if useful lines remain.
- For a declaration, run `jbcontext callers <ref>`, `jbcontext callees <ref>`, `jbcontext references <ref>`, `jbcontext implementations <ref>` or `jbcontext tests <ref>`.
- Check the path and signature when names collide. Treat partial or heuristic results as leads. Use exact search for exhaustive matches.
- After an edit or a stale reference, explore the target again. Use `jbcontext expand <ref> --repeat` after context loss. Reserve `--full` for a necessary complete range since it bypasses the budget.

Stop when the evidence is sufficient. Avoid reopening whole files or repeating the same query.

If the CLI lacks `explore` or cannot write its local cache, use `jbcontext search "<behavior>"` for discovery, then read the relevant lines. Narrow a retry with `jbcontext search -p <directory> "<behavior>"`.

Report the path through the code with file:line locations, references where useful, and any unresolved steps. Quote only the lines needed to support the answer.
