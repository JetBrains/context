---
name: context-search
description: "Find code by meaning with Air Context and inspect exact names and structure through enabled jbcontext Accio tools."
---

# Repository search with {{JBCONTEXT}}

Read known files directly and reuse discovered locations. Use these commands for missing context; repeat a query only for a new question or relevant code changes.
Semantic search always uses Air Context (`{{JBCONTEXT}} search` or registered `code_search` MCP).
Do not invoke Accio directly or use its semantic/context search.

| Need | Command |
|---|---|
| Behavior or meaning | `{{JBCONTEXT}} search "question"` |
{{ACCIO_TOOLS}}

Only the listed Accio commands are enabled. Read and edit known files directly.
If a capability is disabled, unsupported, or unavailable, use the existing fallback and briefly state why.
Empty or incomplete results do not prove absence; check scope, spelling, and coverage.
For additional syntax, options, or result interpretation, run `{{JBCONTEXT}} <command> --help` when needed.
