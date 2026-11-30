# Tools

## Semantic Code Search (jbcontext)

`jbcontext search` is a semantic search CLI (Bash) over this repository's indexed code. It ranks code chunks by
meaning, not by links: it does not compute callers, implementations or a call graph.

Default first move on a code-change task: chain one search into the grep or cat you were about to run, even when the
repo has an AGENTS.md/CLAUDE.md or the issue names a file, class or symbol. Skip it only when prefetched jbcontext
results for this task are already in context, or the task involves no code (git, builds, shell config, diff review).

```bash
jbcontext search "<observed vs expected behavior> <Name>"; grep -rln "<Name>" .
jbcontext search -p <dir relative to project root> "<behavior only>"
```

Why: grep and cat follow links that start at a name. Many fixes also touch code with no link to it: a per-module or
per-vendor copy of the same list or rule, a CI workflow or gradle convention script that sets the same value, a DTO,
a resource template, or a config key read through DI. A search over the behavior reaches these by meaning, and chained
it costs no extra turn. If the bundle shows only the named file and its tests, the fix is local; proceed.

### Reading the bundle
The whole output is about 100-140 lines (~1.5k tokens), smaller than one source file. Run it unpiped, without head,
tail or grep, and read all of it: both the code snippets at the top and the numbered `File:` paths below them.
- Snippets 1-5 are raw chunks of up to 750 chars. They are not deduplicated by file and they include tests.
  - Several snippets from one file mean that file is dense with your behavior. Read it once, in full.
  - A snippet cut with `...` lacks the class header, supertype, annotations, injected fields and constants. Before
    editing a file, read the whole file rather than slicing around the snippet's line numbers.
  - Snippets from `*Test*` or `testData/` show what is covered; the production class they exercise is the suspect.
- Paths 6 and below have no preview, but they ranked for your behavior. Scan roughly entries 6-20 for non-test files:
  sibling implementations, `*Parser`, `*Validator`, `*Config`, `*Dto`, `*Provider`, `.yml`, `*.gradle.kts`, `resources/`.
- If entries 1-20 hold two or fewer production files, tests or fixtures crowded the ranking. Chain one scoped search
  into your next command (`jbcontext search -p <module>/src/main "<behavior only>"`) dropping the over-matched symbol.
- If none of snippets 1-3 contain the issue's literal domain word or error key, they may be a semantic neighbor;
  verify with `grep -rli "<key word>" .` before working inside that package.
- The bundle is a ranked sample: a listed file is a lead, and a missing one proves nothing.

### Next command: read suspects and triage bare paths in one call
When entries 6-20 include plausible non-test files, cat your top 1-2 production suspects and triage 5-8 of those bare
paths in the same Bash call. Small files print whole (a missing filter or dedup step has no literal to grep for);
larger files print declarations and matching lines:
```bash
cat <suspect1> <suspect2>; for f in <path6> <path8> <path11>; do n=$(wc -l <"$f"); echo "== $f ${n}L"; if [ "$n" -le 60 ]; then cat "$f"; else grep -n -m 8 -iE "<term>|<Name>|class |object |interface |enum " "$f"; fi; done
```

### Acting on what you find
- Parallel copies: when snippets or bare paths show siblings sharing a naming pattern (`*Allowlist`, `*Provider`,
  per-vendor rules or lists), read all of them in parallel and apply the same fix to every copy that shares the defect.
  `find . -name "*<Suffix>.*"` catches copies outside the top 50 chunks.
- Delegated helpers: when a suspect delegates parsing, filtering, normalization or validation to a helper listed in the
  bundle, read that helper instead of assuming its output is already clean or deduplicated.
- Exhaustive lists are grep's job: every call site of a changed signature, every use of a shared constant or key.
- `*Test` paths locate unit tests to inspect or extend. Run them only when the repo has a fast targeted test command;
  never bootstrap a full monorepo build (such as jps-bootstrap) or poll build logs.
