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

Further reading is optional. If a snippet is enough, act on it. For missing lines, choose a targeted file read or `jbcontext expand <ref> --budget 800` for unseen lines. Use the reference without brackets in the same checkout. For a specific relationship, use `jbcontext callers <ref>`, `callees`, `references`, `implementations` or `tests` on a declaration. Use exact search for exhaustive matches.

Reuse what you have read. An edit alone never requires another lookup. If a reference is stale, look up the target again only when you need new evidence.

If navigation is unavailable or misses the relevant code, try `jbcontext search "<behavior>"` or a focused text search.
