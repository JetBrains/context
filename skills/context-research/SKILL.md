---
name: context-research
context: fork
agent: Explore
argument-hint: query
description: "Trace a feature or behavior through local code and report the evidence using jbcontext."
---

Research $ARGUMENTS. Start with one focused `jbcontext explore "<question>"` in the checkout. For a known entry point, pass a symbol, file path or `--at path:line[:column]` directly. If you need to narrow discovery, `--scope <path>` also limits subsequent graph queries.

Further reading is optional. If a snippet is enough, act on it. For missing lines, choose a targeted file read or `jbcontext expand <ref> --budget 800` for unseen lines. Use the reference without brackets in the same checkout. For a specific relationship, use `jbcontext callers <ref>`, `callees`, `references`, `implementations` or `tests` on a declaration. Use exact search for exhaustive matches.

Reuse what you have read. An edit alone never requires another lookup. If a reference is stale, look up the target again only when you need new evidence.

If navigation is unavailable or misses the relevant code, try `jbcontext search "<behavior>"` or a focused text search.

Report the path through the code with file:line locations, references where useful, and any unresolved steps. Quote only the lines needed to support the answer.
