# {{JBCONTEXT}} locate

Exact text or regex occurrences: `{{JBCONTEXT}} locate "literal"` or `{{JBCONTEXT}} locate 'pattern' --mode regex`. Pass several texts for independent answers; use `-e '--option-like-text'` for a query starting with a dash, `-i` for case-insensitive search, and `-C 2` for surrounding lines. `--path` aliases `--scope`. Literal queries without an indexable ASCII word need an explicit `--scope <file-or-directory>`; an unscoped query is rejected rather than returning an unsearched zero.

Semantic mode is unavailable through this wrapper; use `{{JBCONTEXT}} search "question"` for Air Context semantic search.

## Scope and results

Use `--scope <path-or-glob>` to narrow searches, `--project <checkout>` for another local checkout,
and `--ref <revision>` for committed code. Air Context semantic search uses its own `-p` / `--path-filter`.
Accio normally searches the working tree and refreshes edited and nonignored untracked files automatically.
Use `--format json` where supported for structured output.
Read availability, quality, completeness, truncation, and coverage notes. Project coverage can be partial
while libraries are building or not loaded; a complete result list does not imply full index coverage.
Out-of-scope or corrected-scope suggestions appear separately as alternatives and are not matches in the
requested scope. Multiple targets have independent numbered text answers. JSON shapes follow the command:
name commands and files return arrays; locate returns one object for one query and an array for several.
Plain output stays header-free. Empty results alone do not prove absence: check scope, spelling, and tool choice.

Exact results omit native ranked fallback suggestions; use Air Context search explicitly for semantic results. In JSON, the optional `ranked` array is empty and `note` names the Air command; exact `hits`, `total`, coverage and completeness retain their native values. `--plain` retains native grep-shaped output.
