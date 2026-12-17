# Tools

## Code navigation (jbcontext)

When you need to locate unfamiliar code, start with one `jbcontext explore "<behavior and known names>"`. Skip discovery for a known location or when you have enough evidence. Check that the result implements the behavior. A matching name in a sample or UI may point to code owned elsewhere.

For a known symbol or a large file you can request a compact view with `jbcontext explore Symbol` or `jbcontext explore src/Client.kt`. Use `--at path:line[:column]` for a declaration or include the column for a usage. Use `--scope <directory>` only when related code outside it can be excluded.

Further reading is optional. If a snippet is enough, act on it. For missing lines, choose a targeted file read or `jbcontext expand <ref> --budget 800` for unseen lines. Use the reference without brackets in the same checkout. For a specific relationship, use `jbcontext callers <ref>`, `callees`, `references`, `implementations` or `tests` on a declaration. Use exact search for exhaustive matches.

Reuse what you have read. An edit alone never requires another lookup. If a reference is stale, look up the target again only when you need new evidence.

If navigation is unavailable or misses the relevant code, try `jbcontext search "<behavior>"` or a focused text search.

## Subagent: `context_explorer`

If delegation is authorized and independent questions remain, use `spawn_agent(agent_type="context_explorer", fork_turns="none", message="<focused question and relevant paths>")`. Reuse the reported evidence.
