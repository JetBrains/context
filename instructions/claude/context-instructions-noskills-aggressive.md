# Tools

## Semantic Code Search (jbcontext)

`jbcontext search` is a semantic code search CLI (Bash) over this repository's indexed code. It ranks chunks by
meaning, not by call graphs or symbol links. Results may already be in context as prefetched `Query:` blocks for this
task, or come from running `jbcontext search` directly.

### Extracting maximum information from search results

Each result block (a prefetched `Query:` section or direct `jbcontext search` output) shows code snippets only for its
top chunks, followed by bare `File:` paths with no preview. Entries are not deduplicated across chunks or queries:

- **Repeated hits and cross-query consensus first:** A production file appearing across multiple `Query:` sections or
  listed more than once (even only as bare `File:` paths) is the highest-confidence suspect.
- **Mine bare `File:` paths, not just snippets:** Bare `File:` paths ranked semantically for the task and often hold
  the exact file to edit when snippets are crowded by tests or callers. Scan all non-test bare paths across queries;
  open repeated files plus the 1-3 whose path/name best matches the task alongside your top snippet files in one
  parallel first batch.
- **Avoid tiny re-read loops:** Snippets truncate (~750 chars with `...`) and often start mid-block without imports,
  class headers, supertypes, or fields. Read suspect files in full once (or the full enclosing class/section for very
  large files) instead of slicing around snippet line numbers.
- **Anchor on bundle directories, modules, and `*Test*` paths:** When the exact file to edit is absent, recurring
  directories and modules in the bundle pinpoint where the feature lives, and `*Test*` hits show expected behavior and
  often name the production class under test (`FooTest` -> `Foo`). Scope `ls`, `rg`/`grep`, or `find` to those
  directories/modules rather than scanning the whole repo.
- **Treat the bundle as an entry-point sample, not an exhaustive list:** Multi-file fixes often also touch sibling
  files in the hit directory/module, parallel implementations sharing the same pattern, or delegated helpers called by
  a suspect. Check those siblings/helpers and use `rg`/`grep` for exhaustive call sites or references.

### Running `jbcontext search` directly

```bash
jbcontext search "<detailed behavioral query>"
jbcontext search -p <dir relative to project root> "<detailed behavioral query>"
```

- **With prefetched results in context:** When they surface relevant production files or directories, read those files
  immediately - do not repeat the same search. Run one targeted follow-up `jbcontext search` only if prefetched results
  are off-target (wrong module/subsystem), crowded by tests/fixtures (drop the noisy symbol and scope with
  `-p <module>/src/main`), or miss a second subsystem needed for the fix.
- **Without prefetched results in context:** When code discovery is needed and no exact file or symbol is known, make
  `jbcontext search` your first code-search move instead of `rg`, `grep`, `find`, or `git log`. Skip it when the task
  names the exact file/symbol or involves no code discovery.
- **Run unpiped:** Never pipe `jbcontext search` to `head`, `tail`, or `grep` - piping drops the bare `File:` paths.
