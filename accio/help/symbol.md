# {{JBCONTEXT}} symbol

Find declarations and bounded source bodies: `{{JBCONTEXT}} symbol Service.run --source-lines` prints a function's first 30 lines or a type outline; `--source-lines all` requests the whole body and `--source-lines N` sets a line limit. Use `--at path:line[:column]` for a known position or `--pattern AgentConsTest --kind class` for an IDE-style name pattern. Multiple names or positions produce independent answers.

Known methods support exact `symbol Owner.member`. Fuzzy patterns match declaration names; qualification filters types, not method owners. `--pattern 'Owner.*' --kind method` does not restrict methods to that owner. For fuzzy method discovery use an unqualified `--pattern` with file/directory `--scope`.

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
