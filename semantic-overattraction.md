**Scope Boundary: Pure Semantic Retrieval + Entity Role/Importance (`jbcontext` vs. `decider-rag`)**

Keeping 1-hop neighborhood expansion (`imports`, `supertypes`, `callers`/`callees`) out of `jbcontext` gives a clean separation of concerns between the two prototypes—and checking `jetbrains-ai-platform` against our `332` live `v3` bundles (`#7753940` + `#7753955`) shows major headroom inside **pure semantic search + per-entity role/importance metadata** alone.

One immediate cleanup this boundary implies: `RoleDescriptorFormatter.kt` (`computeIntraBundleLinks`, lines `196–200`, `276`) currently emits intra-bundle structural links (`used by: #k` and `refs: #k`). Under your scope, we should **drop `used by:` and `refs:`** (keeping either zero cross-file links or only naming-pattern `peers:`) so `jbcontext` stays strictly focused on semantic retrieval, anti-overattraction diversification, and intrinsic entity role/importance.

---

**Part 1: Why Semantic Search Currently Over-Attracts (Live Data + Code Root Causes)**

Auditing the `332` live `v3` caller bundles alongside `SearchCommand.kt`, `EmbarkSearchClient.kt`, `SearchAPI.kt`, `RoleDescriptorFormatter.kt`, and `PrefetchHook.kt` exposes **three concrete over-attraction bottlenecks**:

**1. Raw Chunk-Pool Starvation Before File Deduplication (`69.0%` of Live Calls)**

In `SearchCommand.kt` (`line 360`) and `SearchOutputDefaults` (`EmbarkCliConfig.kt:316`), `jbcontext` requests `topK = 50` **raw chunks** from the index, and `RoleDescriptorFormatter.kt` (`lines 243–274`) deduplicates per file and separates `[test]` / `[fixture]` **only after** those `50` chunks return:
- Across all `332` live `v3` calls, **`69.0%` (`229 / 332`) failed to reach `15` unique production files** out of `50` raw chunks; **`47.9%` (`159 / 332`) got `< 10`**, and **`23.8%` (`79 / 332`) got `≤ 5` unique production files**:
  - `YT_IDEA-277095` (`seed=3`): `49 / 50` chunks went to tests + duplicates, leaving **`1` production file** (`SpringDataMethodInconsistencyInspection.html`).
  - `YT_IDEA-277126`: a single giant schema (`liquibase-schema.json`) swallowed nearly the entire `50`-chunk pool, leaving **`1–2` production files**.
  - `YT_IDEA-296962`: `50` chunks collapsed to **`3` production files** + `5` test files.
- Worse, in `EmbarkSearchClient.kt` (`lines 56–108`), `RerankerMode.FAST` (`POINTWISE_QWEN`) runs a 2-step pipeline (`candidatesPoolSize = topK * 1 = 50`), spending reranker budget scoring 20–40 duplicate chunks of the same file/test instead of distinct candidate files.
- Meanwhile, `SearchAPI.kt` (`lines 16–19`) already allows **`MAX_SEARCH_RESULTS = 100`** per request (and `MAX_SEARCH_DEPTH = 1_000` via `offset`), so half of the single-roundtrip server capacity is currently unused.

**2. Directory / Subsystem Monopolization in the Top-15 File List**

Even when `≥ 15` unique production files survive, `RoleDescriptorFormatter.kt` (`line 273`) ranks files strictly by their single highest chunk score (`shownPrimary = primaryList.take(15)`):
- In **`14.2%` (`47 / 332`)** of live calls, **one single directory takes `5–10` of the `15` primary slots** (e.g., 7 sibling classes in one plugin/DTO package).
- Whenever the `15`-file cap is hit (`103` trials), **gold-file recall drops from `40.2%` to `30.5%`**, and **`95.4%` (`165 / 173`) of the missed gold files sit outside the dominant directory** (a second module, config file, or CI workflow crowded past `#15`).

**3. `PrefetchHook` Collapses Multi-Query Diversification & Role Metadata**

`PrefetchHook.kt` (`lines 33–36`, `58–67`, `118–122`) has two legacy `HYBRID` assumptions:
- Line `121` (`if (rank < MAX_CODE_BLOCKS) block else block.substringBefore('\n')` with `MAX_CODE_BLOCKS = 3`) strips every line after line 1 on ranks `#4–#10`, **deleting the entity spans, role summaries, and `does:` digests** added in `RoleDescriptorFormatter`.
- Line `62` of `PrefetchHook.systemPrompt` instructs the query writer to emit **only `1` query** whenever the prompt names a class, method, or file—disabling multi-query semantic diversification on the exact tasks where the named anchor over-attracts all chunks onto one file.

---

**Part 2: Semantic Expansion & Diversification Levers (Zero Graph Traversal)**

All four mechanisms below operate strictly on semantic retrieval and file-score ranking inside `indexing-cli` / `indexing-code-client-search`:

1. **Expand Raw Chunk Pool to `SearchAPI.MAX_SEARCH_RESULTS = 100` + Pre-Rerank Per-File Cap**:
   - Retrieve `100` raw chunks on `step = 0` (`SearchDefaults.kt` / `SearchCommand.kt`, zero extra HTTP round-trips for `RerankerMode.OFF`, and for `RerankerMode.FAST` prune `candidatesWithContent` locally before `step = 1` to at most `K_file = 3` chunks per production file, `2` per test file, `0` `testData` chunks).
   - Optional **starvation fallback (`offset = 100`)**: Only when `step = 0`'s `100` chunks still yield `< 6` unique production files (the `liquibase-schema.json` / giant-test-suite pathology), fetch one `offset = 100` page so a single file can never blind semantic search.
2. **Submodular / Diminishing-Returns File Diversification (Package & Subsystem Diversity)**:
   - Keep `#1–#2` untouched by raw semantic score, then rank `#3–#15` with a gentle diminishing-returns discount on already-represented directories/packages and identical roles:
     `diversifiedScore(f) = maxScore(f) − α · countSameDirAlreadyPicked − β · countSameModuleAlreadyPicked` (e.g., `α = 0.035`, `β = 0.015`).
   - If package `A` has 8 files at scores `0.84..0.78` and module `B` / `.github/workflows` has a secondary semantic hit at `0.76`, `A` keeps its top 2–3 representatives while `B`'s `0.76` hit surfaces at `#5` instead of `#18`.
3. **Adaptive List Expansion by Score Distribution (Instead of Hard `15`)**:
   - Rather than a rigid `MAX_PRIMARY_FILES = 15`, render **full role descriptors** for the top `10–12` diversified files and, when the score curve stays flat (`score ≥ maxScore − 0.12`), include an **expanded compact semantic tail (`#13–#22`, 1 line per file: score + specific role + main entity + size)** so flat multi-module queries don't cliff-cut valid candidates at `#15`.
4. **Diversified Sub-Queries & Full Role Blocks in `PrefetchHook`**:
   - Raise `MAX_CODE_BLOCKS` in `PrefetchHook.kt` (since role-descriptor blocks average `~3–5` lines / `220` chars rather than `750`-char snippets, `8–10` full role blocks easily fit inside `MAX_CONTEXT_CHARS = 9500`), and fuse across queries via **Reciprocal Rank Fusion (RRF)** so a file matching 2 semantic angles ranks higher without duplicating blocks.
   - Update `PrefetchHook.systemPrompt` so that even when an issue names a class/method, a 2nd query can target **configuration / validation / sibling handlers of the described behavior** without naming that class (avoiding over-attraction on the named symbol).

---

**Part 3: Pure Entity Role & Importance Metadata on Current Semantic Hits**

In our `4,714`-read trajectory audit, **`39.5%` (`167 / 423`)** of unedited in-bundle reads were false-positive neighbors and **`47.7%` (`202 / 423`)** were opened just to see *what kind of entity the file was* (`interface` vs. `DTO` vs. `constants` vs. `@RestController` vs. `@Configuration`). All of that can be answered strictly from **the hit's own semantic match profile + single-file declaration**, with **zero cross-file structural links**:

| Metadata Dimension | What `RoleDescriptorFormatter` Shows Today | Proposed Semantic / Role / Importance Metadata | Why It Helps (Without Structural Graph) |
|---|---|---|---|
| **1. Semantic Relevance & Hit Density (Importance)** | **Hidden** — rank `#1` (`score 0.91`, `6` chunks matched) looks identical to rank `#14` (`score 0.36`, `1` chunk matched), and duplicate chunks are silently discarded | Show **`score` + chunk-hit multiplicity** on the header, e.g. `0.88 [service · 5 hits]` vs. `0.44 [helper · 1 hit]`, plus a **`--- lower-confidence semantic matches (<0.55) ---`** divider | Converts multi-chunk over-attraction from *wasted slots* into an **importance signal**: a file where 5 distinct methods matched the query is the semantic center of gravity, whereas a 1-hit `0.42` file is clearly peripheral. |
| **2. Specific Architectural Role Badge** | ~`90%` of code files get the generic badge `[main]` | Refine `[main]` from the file's own declaration/annotations/path into **`[controller]` / `[endpoint]`, `[service]`, `[config-code]`, `[validator]` / `[inspection]`, `[parser]` / `[converter]`, `[repo]` / `[client]`, `[dto]` / `[model]`, `[enum]`, `[constants]`, `[interface]` / `[spi]`, `[util]`** (keeping `[ci]`, `[build]`, `[config]`, `[schema]`, `[data]`) | Immediately tells the agent *what architectural role* each semantic hit plays—distinguishing an entry point, contract interface, business-logic service, passive DTO, and constant table at a glance. |
| **3. Entity Scale & Surface Importance** | Only total line count `(412L)` and up to 3 matched spans | Add compact **intrinsic entity weight** from the same single-file scan: `(412L, public interface, 8 methods)` vs. `(68L, internal data class, 6 fields)` vs. `(95L, object, 18 consts)` | Distinguishes a core public contract or large service from a tiny internal helper or passive value object—directly cutting the `202` contract-triage reads without exposing any import/call graph. |
| **4. Entry-Point / Framework Role Qualifier** | Stripped by `stripAnnotations = true` | Preserve **one intrinsic role qualifier** when present on the declaration itself: e.g., `@RestController("/api/environments")`, `@ExtensionImpl`, `@Configuration`, or CLI command name | Tells the agent *"this entity is an external/framework entry point"* (part of its **role**, not its neighborhood) in ~25 chars. |
| **5. Named Test Spans in `Related tests:`** | `- [test] FooTest.kt (723L) [L410-445, L890-920]` (anonymous line ranges -> `1.73` reads/test file) | `- [test] 0.83 FooTest.kt (723L, 3 hits) [L410-445: testDuplicateMirror; L890-920: testSyncStatus]` | Pure single-file span labeling on semantic test hits—lets the agent jump to the exact test case on the first read. |

---

**Concrete Output Sketch Under This Scope**

```text
1. 0.89 [service | 4 hits] server/.../YouTrackModule.kt (184L, public class, 6 methods)
   L84-131: YouTrackModule > fun processCommand(command: YouTrackCommand, ...)
     does: when(executionOnResolvedPolicy) -> getIssueSafe -> applyCommand
     match L96: val issue = youTrackService.getIssueSafe(issueId)

2. 0.81 [parser | 2 hits] server/.../YouTrackFixedIssuesParser.kt (30L, public class, 2 methods)
   L10-28: YouTrackFixedIssuesParser > fun parseFixedIssues(commits: List<Commit>): List<IssueId>
     does: commits.flatMap { getFixedIssues(it.message) }.toList()

3. 0.78 [validator | 1 hit] ultimate/.../UltimateReviewApprovalCheck.kt (112L, internal class, 3 methods)
   L44-69: UltimateReviewApprovalCheck > private fun collectIssues(...)
     does: parseFixedIssues -> distinctBy { it.idReadable } [no literal: command]

--- lower-confidence semantic matches (<0.60) ---
4. 0.56 [dto | 1 hit] server/.../dto.kt (94L, 5 data classes)
   L12-29: data class YouTrackCommand(val issueId: String, val executionOnResolvedPolicy: Policy, ...)

Related tests:
- 0.85 [test | 3 hits] server/.../YouTrackModuleTest.kt (243L) [L118-152: check deduplication; L154-190: resolved issue policy]
```

Notice what is **removed** (`used by:`, `refs:`, `ext refs:`, cross-file `supertypes`) and what **replaces** it:
- Multi-chunk semantic over-attraction becomes an explicit **importance signal** (`[service | 4 hits]`) while pre-rerank chunk capping keeps those 4 chunks from starving the candidate pool.
- Directory/module diminishing-returns diversification ensures `#2` (`parser`) and `#3` (`validator` in another module) aren't pushed past `#15` by 6 sibling files from one directory.
- Every piece of metadata (`0.89`, `4 hits`, `[service]` / `[parser]` / `[dto]`, `public class, 6 methods`, `5 data classes`, named test spans) describes **only the semantic hit itself and its role/importance**.

---

**Suggested Order to Implement & Measure**

1. **Offline recall check on pool expansion + diversification (`SearchDefaults` / `EmbarkSearchClient` / `RoleDescriptorFormatter`)**: Raise raw chunk retrieval `50 -> 100` (with pre-rerank per-file chunk cap `≤ 3` and `0` `testData`), add directory/module diminishing-returns (`α`, `β`) on `#3–#15` + adaptive compact tail, and measure **gold-file recall @ 15** offline on our cached local indices before spending agent tokens.
2. **Pure role & importance formatter update (`RoleDescriptorFormatter` + `PrefetchHook`)**: Drop `used by:` / `refs:`, refine `[main]` into specific architectural roles, add `score` + `N hits` + confidence cliff divider + intrinsic entity summary + named `Related tests:` spans, and lift `PrefetchHook.MAX_CODE_BLOCKS` from `3` to `8–10`.
3. **Validate in `local-lab` -> publish `dev` CLI -> run `SWE-bench LG Private`** on both Opus 5.5 and Sonnet 5.5.