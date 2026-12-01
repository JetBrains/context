# Tools

## Semantic Code Search (jbcontext)

`jbcontext search` is a semantic code search CLI over this repository's indexed code. It ranks code chunks by meaning,
not by call graphs or keyword links.

### Usage

```bash
jbcontext search "<detailed and descriptive query>"
jbcontext search -p <path> "<query>"  # <path> must be relative to the project root
```

### Query Tips

- Be descriptive: "Where is a function that validates user email addresses" > "email"
- Include context: "Find error handling middleware for HTTP requests with logging"
- Specify what you're looking for: "React component that renders a modal dialog"

### How to use it

- Start with `jbcontext search` before planning, editing, or exact search in unfamiliar code when you do not yet know
  the right file, subsystem, implementation, or related test.
- Semantic search also finds code with no direct import, call, or symbol link to a known file or class: sibling or
  per-vendor copies of the same rule, CI workflows, build scripts, DTOs, resource templates, or DI/config keys. Run a
  behavioral search when a fix may span beyond a single named symbol.
- Use one focused natural-language query per search. Do not start with `grep`, `rg`, or `find` while the search problem
  is still semantic or exploratory.
- **Run unpiped:** The full output is already bounded and compact (~100-140 lines / ~1.5k tokens, smaller than one
  source file). Never pipe `jbcontext search` to `head`, `tail`, or `grep` - piping drops the bare `File:` paths below
  the snippets.

### Extracting maximum information from search results

Each `jbcontext search` output shows code snippets only for its top chunks, followed by bare `File:` paths with no
preview. Entries are not deduplicated across chunks:

- **Repeated hits first:** A production file appearing more than once in the results (as multiple snippets or repeated
  bare `File:` paths) is the highest-confidence suspect.
- **Mine bare `File:` paths, not just snippets:** Bare `File:` paths ranked semantically for your query and often hold
  the exact file to edit when top snippets are crowded by tests or callers. Scan all non-test bare paths and open
  repeated files plus the 1-3 whose path/name best matches the task alongside your top snippet files.
- **Avoid tiny re-read loops:** Snippets truncate (~750 chars with `...`) and often start mid-block without imports,
  class headers, supertypes, or fields. Read suspect files in full once (or the full enclosing class/section for very
  large files) instead of slicing around snippet line numbers.
- **Anchor on result directories, modules, and `*Test*` paths:** When the exact file to edit is absent, recurring
  directories and modules pinpoint where the feature lives, and `*Test*` hits show expected behavior and often name the
  production class under test (`FooTest` -> `Foo`). Scope `ls`, `rg`/`grep`, or `find` to those directories/modules
  rather than scanning the whole repo.
- **Treat results as an entry-point sample, not an exhaustive list:** Multi-file fixes often also touch sibling files in
  the hit directory/module, parallel implementations sharing the same pattern, or delegated helpers called by a suspect.
  Check those siblings/helpers and use `rg`/`grep` for exhaustive call sites or references.
- **Refine on misses or test crowding:** Once you get a relevant hit, switch to direct file reads. If the first search
  did not locate the code - or top hits are crowded by tests/fixtures - run one follow-up search yourself, narrowed with
  `-p <directory/module/src/main>` or reworded in behavioral terms (dropping over-matched symbols), before considering
  `context_explorer`.

## Subagent: `context_explorer`

For broader or multi-step exploration that your own searches did not resolve,
delegate to the `context_explorer` subagent. It is a read-only agent that runs several
`jbcontext search` queries in its own context, reads the promising files, and
returns concrete `file:line` references with inline code snippets and a
confidence note - so this thread stays uncluttered by intermediate search output
and does not have to re-read the same files.

### How to spawn it

- Spawn it with: `spawn_agent(agent_type="context_explorer", fork_turns="none", message="<intent>")`
- `spawn_agent` runs in the background - you can read a file you already know is relevant, check the environment, but don't perform exploration while it's running.
- Always call `wait_agent` once that known work (if any) is done, otherwise you never get the report.
- Use its snippets directly: re-open a file it quoted only for lines it did not show.


## When to use `jbcontext search` CLI vs. `context_explorer` subagent

Spawning `context_explorer` blocks you until its report arrives, so search
yourself first. Spawn it only when your own two searches did not locate the
code, or when the task clearly spans several separate areas you have not
located yet. Never spawn it once a search hit already names the code to change.
