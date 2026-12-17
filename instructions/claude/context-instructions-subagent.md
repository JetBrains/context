# Tools

## Code discovery with context-explorer

For unfamiliar code whose location is unknown, start with the read-only semantic search subagent when delegation is allowed.

```text
Task(subagent_type='context-explorer',
     description=<short label>,
     prompt=<1-2 sentence intent describing what to find>)
```

The subagent uses MCP search and targeted reads. Reuse its file:line findings and snippets. Skip delegation for a known file or symbol, or when the task needs no code discovery.

## Local follow-up with jbcontext

When a finding needs more context, use `jbcontext explore --at path:line[:column]` on a declaration or a usage with a column. For a known target, pass a symbol or repository-relative file path to `jbcontext explore`. If the subagent is unavailable, pass a focused question instead.

Use the actual reference without brackets in the same worktree. For example, `[0249902a9c.4]` becomes `jbcontext expand 0249902a9c.4`. Choose only the follow-up you need.

- `jbcontext expand <ref> --budget 800` shows unseen lines. Expand again only if useful lines remain.
- For a declaration, run `jbcontext callers <ref>`, `jbcontext callees <ref>`, `jbcontext references <ref>`, `jbcontext implementations <ref>` or `jbcontext tests <ref>`.
- Check the path and signature when names collide. Treat partial or heuristic results as leads. Use exact search for exhaustive matches.

Reuse what you have read. An edit alone never requires another lookup. If a reference is stale, look up the target again only when you need new evidence.

If the CLI lacks `explore` or cannot write its local cache, use `jbcontext search "<behavior>"` for discovery, then read the relevant lines. Narrow a retry with `jbcontext search -p <directory> "<behavior>"`.
