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

Further reading is optional. If a snippet is enough, act on it. For missing lines, choose a targeted file read or `jbcontext expand <ref> --budget 800` for unseen lines. Use the reference without brackets in the same checkout. For a specific relationship, use `jbcontext callers <ref>`, `callees`, `references`, `implementations` or `tests` on a declaration. Use exact search for exhaustive matches.

Reuse what you have read. An edit alone never requires another lookup. If a reference is stale, look up the target again only when you need new evidence.

If navigation is unavailable or misses the relevant code, try `jbcontext search "<behavior>"` or a focused text search. For similar snippets, use `jbcontext search "<code snippet>"`. For other repositories, use the multi-repo search workflow.
