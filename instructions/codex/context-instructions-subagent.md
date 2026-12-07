# Tools

## Semantic Code Search (jbcontext)

You have access to `jbcontext search` for searching the codebase semantically.
It finds code by meaning, not just keywords.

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

- Start with `jbcontext search` before planning, editing, or exact search in unfamiliar code when you do not yet know the right file, subsystem, implementation, or related test.
- Use one focused natural-language query per search.
- Do not start with grep, ripgrep, or find when the search problem is still semantic or exploratory.
- Once you get a relevant hit, switch to direct file reads. If the first search did not locate the code, run one follow-up search yourself - narrowed with `-p <directory of the best hit>` or reworded in code terms - before considering `context_explorer`.

### Reading files after a search

Every step you take and every line you print is sent again with each later step, so both cost: read what the results point at, in as few steps as you can.

- Open the files the search results point at, starting with the top hits, and open them together in one command (for example several `sed -n` ranges joined with `;`). Prefer files the results list over paths you guess from directory names.
- Snippets show line numbers (`83| ...`). When a snippet shows the code you need, print a range around it (`sed -n '<first-40>,<last+80>p' <file>`) instead of the whole file. If the range is not enough, print the whole file once.
- Test files are the exception: in a test file you will extend or whose tests cover the change, read the class setup and the existing tests of the same feature, starting from the top of the class, to see what the tests already assert.
- Before you edit, make sure you have found every place the change must reach: other objects of the same kind that are set up together (a second build type or configuration, another overload, an interface and its implementations) and the callers the existing tests exercise. Then read only what the change depends on (a function it calls, a type it uses, an existing test) and edit.
- Do not search again to confirm a hit you already have. Search again only when the results did not point at the code.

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
