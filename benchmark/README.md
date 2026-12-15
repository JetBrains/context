# Benchmarks

- [`poc-air-context.py`](#poc-benchmark): a customer PoC. It runs task templates on the customer's repository, with and without Air Context, headless, and reports the exploration Air Context saves.
- [`single-query-bench-claude.sh` / `.ps1`](#single-query-claude-code-benchmark): one query in the interactive Claude Code TUI, with and without Air Context.

# PoC benchmark

```bash
curl -fsSLO https://raw.githubusercontent.com/JetBrains/context/main/benchmark/poc-air-context.py
curl -fsSLO https://raw.githubusercontent.com/JetBrains/context/main/benchmark/poc-templates.json
python3 poc-air-context.py check poc-templates.json --repo https://github.com/acme/shop.git   # criteria; indexes and pins
python3 poc-air-context.py run poc-templates.json --repo https://github.com/acme/shop.git \
  --agent claude --model claude-opus-5-5 --runs 3 --live
python3 poc-air-context.py report <results-dir>   # rebuild and reopen the report
python3 poc-air-context.py cleanup   # remove the checkouts, pins and leftovers; results stay
```

`run --live` prints each session as it happens: resets, warm-up, hooks and prefetched files, every tool call with its phase, where exploration ends, when an expected file first comes up, and the result. Without it, `run` prints one line per run. At the end the report opens in the browser (`--no-open` to skip; never in a pipe, CI or SSH session).

**Requires:** python3 3.9 or later (standard library only), git, and `jbcontext` after `jbcontext login`. Also `claude` or `codex`, signed in. Runs on macOS and Linux.

**Claude Code login:** each run uses a fresh config dir. API keys, `apiKeyHelper` and Linux credentials carry over into it. A macOS subscription login stays in the keychain and does not. In that case run `claude setup-token` once, then `export CLAUDE_CODE_OAUTH_TOKEN=<token>`. The preflight call reports this before anything else runs.

## Templates

The templates file holds only the tasks. The repository comes from the command line. [`poc-templates.json`](poc-templates.json) has 12 everyday tasks that fit most product repositories: 9 questions about how the code works and 3 changes; add or replace them with your own.

```json
{
  "templates": [
    {
      "id": "order-total",
      "prompt": "Customers see a wrong order total when a coupon and a gift card are combined. Where is the total computed? Name the file and method. Don't change any code.",
      "expected_files": ["OrderTotalCalculator.java"]
    }
  ]
}
```

| Field | |
|---|---|
| `id` | Letters, digits, `.`, `_`, `-`. Names the results folder. |
| `prompt` | The task, written in the reporter's words. |
| `expected_files` | Optional. File names or repo paths the answer lives in. `check` reports their search rank, and `--live` marks when one first comes up. |

| Flag | |
|---|---|
| `--repo` | Required. Git URL or local clone. A local clone only lends its objects: the checkout gets none of its refs, stash or edits. |
| `--revision` | Sha, branch or tag. Defaults to the head of the default branch, resolved once per invocation. |
| `--home` | The PoC home: it holds the checkouts (`checkouts/`) and the locks of checks and runs in progress (`.active/`). Defaults to `$POC_AIR_CONTEXT_HOME`, else `~/air-context-poc`. Put it where the customer's source may live, for example an encrypted volume or a disk with room for a monorepo. |
| `--subagents` | `run` only. Let the agent start subagents; off by default (see [What a run does](#what-a-run-does)). |
| `--out`, `--fresh` | `run` only. The results folder; by default `./poc-results/<repo>-<agent>-<model>[-<effort>]`, reused by the next run of the same command (see [Re-running](#re-running)). `--fresh` starts a new timestamped folder instead. |

The script creates its folders, the results folders included, readable by your user only (`0700`): they hold the customer's code. A home other than the default is recorded in `~/air-context-poc/places.json`, so that `cleanup` finds it.

**Large repositories: pass a local clone.** With a git URL, the checkout downloads the revision first (only its commit with the default `--fetch-depth 1`, the full history with `0`), which takes many minutes for a large repository. A local clone (`--repo ~/src/shop`) lends its objects instead, so nothing is downloaded. The clone should be:

- complete: a shallow clone breaks `git log` in the agents' sessions, and a partial one (`--filter`) cannot provide the files;
- recently fetched: without `--revision`, the revision is `origin/HEAD` as of the clone's last fetch.

The clone is only read: its working tree, branches and stash stay as they are. Either way, the checkout then writes every file of the revision, about 3 minutes for 1.5 million files. Git shows no progress during the download and the file writing; the output says which step is running and reports the elapsed time every 30 seconds.

Tasks where the reporter's words differ from the code's are the ones where search pays off. A ticket that already names the file shows nothing.

## Repository criteria (`check`)

| Check | Passes when | Otherwise |
|---|---|---|
| remote | The clone has an `origin` remote. | Fail: the repository id comes from it, so nothing can be indexed. |
| checkout | A dedicated clean checkout of the revision exists under `<home>/checkouts`. It has no refs past HEAD, so `git log --all` cannot reach the fix. | |
| size | Size class M or above (≥ 2M LOC) and ≤ about 1 GB of source. LOC = source bytes / 40; classes: XXS < 300K, XS < 1M, S < 2M, M < 10M, L < 24M, XL. | Warn: below M, Air Context's cost and latency savings can be invisible. Above the user-mode limit, indexing needs `jbcontext --ci index` with an org service account. |
| index | The revision is indexed. If not, `jbcontext index --force` indexes exactly HEAD. | Fail, with the reason (too large, not logged in, …). |
| pin | `repository-revision` is set for the checkout, and `git-remote-url` is unset (when set, the pin is ignored). | Fail. |
| search | A search for the prompt serves the pinned revision. Also reports the expected file's rank in the top 20. | Fail on a wrong revision. Warn when the expected file is not in the top 20. |

Every jbcontext call runs with `JBCONTEXT_DISABLE_LOCAL_OVERLAY=1`. The local overlay is keyed by repository, not by checkout, so without this, edits in another clone of the same repo leak into the results. Overlay-off indexing also leaves the watch daemon on that other clone.

## What a run does

For each run × template × arm (arm order alternates between runs):

1. **Fresh agent home** (`CLAUDE_CONFIG_DIR` / `CODEX_HOME`). It holds the login and nothing else from the user: no CLAUDE.md, rules, hooks, plugins, MCP servers or auto-memory. `CLAUDE.md` files above the checkout are excluded too.
2. **With:** Air Context as `jbcontext setup-agent --agent=<agent>` installs it (`--auto` unless `--setup` says otherwise), copied into that home. **Without:** `jbcontext` is shadowed on `PATH`, and for Claude it is also denied.
3. **Unique run id** in the system prompt (Claude) or `AGENTS.md` (Codex), so no run reads another run's prompt cache.
4. **Warm-up** `hi` with the same config and run id. The measured session then starts with the tools and system prompt already cached, as an ongoing session would. *Warm read* in the report confirms it. Use `--no-warmup` to measure cold starts.
5. **Measured session:** headless, one prompt, web tools and subagents off, permissions bypassed. Each stdout event is time-stamped. The agent's changes are saved as `diff.patch`, then the checkout is fully reset (`reset --hard` + `clean -fdx`). Before and after the warm-up a fast status check skips the reset when nothing changed; on macOS and Windows git's file-system monitor makes that check take about 1 s on a monorepo.

The repository's own agent setup (`.claude/settings.json`, skills, `AGENTS.md`) applies to both arms, as it would for the customer's developers.

Subagents are off because whether an agent starts them is random. At high effort, a broad task sometimes fans out to hundreds of subagent calls in one run and to none in the next. One such run costs 10–30 times as much as one without, so it decides the totals more than Air Context does. For Claude Code the subagent tool (`Agent`, formerly `Task`) is denied; for Codex the multi-agent features are disabled. `--subagents` turns them back on. The report then flags the runs that started subagents and gives the totals without their tasks.

### Re-running

The results folder is named after the repository, agent, model and effort, so running the same command again finds the earlier runs. A finished run is kept when it matches the planned one: same repository, same commit (a branch that moved runs again), same prompt, warm-up and subagents on or off as before and, with Air Context, the same `--setup` flags. Anything else runs again and replaces it, and the log says why. Failed, timed-out and interrupted runs always run again. A changed `expected_files` list does not rerun anything: the saved session is scored again. Raising `--runs` keeps the runs already made and adds the new ones.

The report covers what the last command asked for: the tasks in its templates file, its `--arms` and its number of runs. Other runs stay in the folder for a later command that asks for them again. Each run records the agent and jbcontext versions it used, and the report notes when they differ between runs. `--fresh` starts a new timestamped folder; `--out <dir>` picks the folder. One `run` writes to a folder at a time.

A run during which the computer slept (a closed laptop lid, for example) is marked `interrupted` and runs again next time. Sleep drops the agent's connection to the model and lets the prompt cache expire, so the run's times and cost would be wrong. Keep the computer awake during `run`; on a Mac, `caffeinate` does not prevent sleep when the lid is closed.

To fix a gold list after a run (an agent found another valid file), edit `expected_files` in the templates file and run `report <results-dir> --reparse --templates <file>`.

## Metrics

| | |
|---|---|
| Exploration time | Launch until the first edit. With no edit, until the last tool result before the answer. Includes hook time. Writing only under a temp directory (`mkdir -p /tmp/x && cd /tmp/x && unzip …`, to read a library's sources) is not an edit. |
| Exploration cost | The session's cost times the share of priced model calls made before that point. With Air Context, it includes the prefetch hook's own query-writing call. |
| Exploration calls | Read/search/navigate tool calls before that point, sub-agents included. |
| Task time / cost | The measured session, from launch until the agent finishes; the warm-up is not included. Cost: Claude Code's own cost plus the hook's call (Claude), list prices × tokens (Codex). |
| Warm read | Tokens the first model call read from cache. 0 means a cold start. |

The report shows the change with Air Context in task cost, task time, exploration cost and exploration time, then without vs. with phase bars (exploration, rest of session) for all tasks and per task, by cost or time, with the exploration and task change for each. Details: the numbers, every run, each task's question with its answers, and the repository checks.

## Results

```
poc-results/<repo>-<agent>-<model>[-<effort>]/
  config.json  checks.json  results.jsonl  report.html  run.log
  runs/<template>/<arm>-<run>/  stream.jsonl  warmup.jsonl  metrics.json  diff.patch  transcripts/
```

The results folder holds the customer's code verbatim: `stream.jsonl` and the transcripts contain every file the agents read and every command output, `diff.patch` their changes, and `report.html` the questions and answers. Only `run.log` is masked. Treat the folder as the customer's confidential data; `results.jsonl`, `config.json` and the report's numbers are the parts without code.

`run.log` is the detailed log to inspect when something goes wrong. It has everything the terminal shows, plus every command with its exit code and time, the output of failed commands, each session's steps and tool calls (with or without `--live`) and tracebacks. Each invocation appends to it, so a re-run continues the same file. Credentials in URLs and common token formats are masked. `check --out <dir>` writes `check.log` the same way.

## Cleanup

`cleanup` puts the machine back as it was before `check` and `run`. It covers the default home, every home recorded in `places.json`, and the one passed with `--home`. It lists what it will remove, asks for confirmation (`--yes` skips it, `--dry-run` only lists), and refuses while a `check` or `run` is in progress in any of these homes; a `check` or `run` started while `cleanup` works refuses in turn. A home that is out of reach (on an unmounted or locked volume) keeps its entry in `places.json` and its revision pins, so a later `cleanup` still finds it.

| Removed | |
|---|---|
| Checkouts | Each checkout this script created, after stopping git's file-system monitor in it. `--repo` and `--revision` narrow the selection. |
| Revision pins | Their `projects` entries in the Air Context config (`~/.jbcontext/config.json`, `%LOCALAPPDATA%\JBContext\config.json` on Windows, or under `JBCONTEXT_HOME`), and entries whose checkout folder is already gone. Everything else in the file stays as it is. |
| Claude Code cache | The per-directory folders Claude Code keeps for the checkouts and the preflight directory (`~/Library/Caches/claude-cli-nodejs` on macOS, `~/.cache/claude-cli-nodejs` on Linux). |
| Temporary files | Your own `poc-air-context-*` items in the temp directory: agent homes (with copies of the agent's login) left by a run that was killed. |
| Helper folders | `.bin` and `.air-context` in results directories under `./poc-results` and those passed with `--results`; a directory without the `config.json` of a results directory is left alone. |
| Directories | The homes, their `checkouts` and `.active` folders, and `places.json`, once nothing else is left in them, and only the folders this script created. Files a file manager adds (`.DS_Store`, `Thumbs.db`, `desktop.ini`) don't keep a folder from counting as empty. |

What stays:

- **Results directories**: the report, `run.log`, transcripts and diffs.
- **Snapshots**: `cleanup` reports whether the PoC built the revision's snapshot. A remote one cannot be removed on its own: `jbcontext remove-index` removes all your snapshots of the repository, including those of your own clones. The server deletes it about 14 days after its last search. An on-device one is removed by the CLI's own cleanup during later `jbcontext index` runs of the repository.
- **Checkouts made by earlier versions of this script**: they carry no mark of this script, so `cleanup` lists them and leaves them. Delete them by hand; the next `cleanup` removes their revision pins.
- **Air Context's own records**: usage statistics and logs of the agents' `jbcontext` calls.

## Limits

- Per-run cost varies a lot, so use `--runs 3` or more before quoting cost.
- Air Context through MCP (`--setup "--mcp"`) is not wired, because runs use `--strict-mcp-config`.
- Codex: there is no official cost, so it is priced from list prices (`--prices` overrides them). Each Codex session has its own cache key, so its warm-up may not warm anything; check *Warm read*.
- `check` saves the revision pin for each checkout in `~/.jbcontext/config.json`, in project scope; `cleanup` removes it.
- A repository over the user-mode index limit (50,000 clusters or 1 GB) can only be benchmarked at a revision that is already indexed (org or CI indexing). Pass that revision as `--revision`; `check` warns about the size and passes when the index exists.

# Single-query Claude Code benchmark

`single-query-bench-claude.sh` (macOS/Linux) and `single-query-bench-claude.ps1` (Windows)
measure the **cost and latency of one query in the interactive Claude Code TUI, with vs.
without JetBrains Context**, in the **warm** steady state a real ongoing session experiences.

## What it does

For each of the two legs — **with** JetBrains Context and **without** — the script:

1. Runs a throwaway **warm-up** TUI session (you type `hi`, `/exit`) that writes Claude Code's
   tools + system prompt prefix into the server-side prompt cache.
2. Runs the **measured** TUI session (you paste the query, do **one** turn, `/exit`), which
   reads that prefix **warm**.

Because the measured session is separate and single-turn, its official cost is the warm cost
of just that query. Both legs are warmed the same way, so the comparison is apples-to-apples.

Metrics are read straight from Claude Code's own records — **no manual pricing**:

- `Cost` / `Wall` / `API` — `lastCost` / `lastDuration` / `lastAPIDuration` from `~/.claude.json`.
- `WarmRead` — `cache_read` on the measured session's first call (from the session transcript).
  `>0` confirms the warm-up worked; `0` means the leg ran cold — re-run it.

Prompt caching is enabled for the run and the original environment is restored on exit.

## Prerequisites

- `claude` (Claude Code CLI) and `jbcontext` on `PATH`.
- **`.sh`**: `bash` + `python3` (reads `~/.claude.json`), and a clipboard tool
  (`pbcopy` / `wl-copy` / `xclip` / `xsel`).
- **`.ps1`**: Windows PowerShell 5.1 or PowerShell 7+.

## Repository & query recommendations

The benchmark is most meaningful when JetBrains Context has real work to do, so context
retrieval measurably changes the answer's cost and quality.

- **Repo size:** prefer a **medium or large codebase — at least ~50K LOC**. On tiny repos the model can
  hold everything in context and JetBrains Context adds little, so the with/without difference
  is noise.
- **Pre-index first:** index the repo before benchmarking so semantic search is warm and the
  results are stable:

  ```bash
  jbcontext index          # run in the repo root; check index availability with: jbcontext status
  ```

- **Query type:** use **semantic "how is X implemented?" questions** — where the answer lives
  in code you'd normally have to hunt for, not something answerable from a file name. For an
  e-commerce project, for example:

  > how is order total amount calculation implemented?

  These exercise semantic retrieval; keyword-trivial or purely conversational prompts won't
  show a representative difference.

## Usage

```bash
# macOS / Linux
./single-query-bench-claude.sh [--model <id>] ["your query"]
```

```powershell
# Windows
./single-query-bench-claude.ps1 [-Model <id>] [-Prompt "your query"]
```

- By default no `--model` is passed, so Claude Code uses its own default model (your `/model`
  setting). Pass `--model` / `-Model` to benchmark a specific one. If the query is omitted,
  you're prompted for it.
- Follow the on-screen steps. Before each Claude launch the script pauses for a keypress so
  you can read the instructions; the TUI then takes over the terminal.
- **In the measured session, do exactly ONE turn** (paste query → wait → `/exit`), or the
  reported cost will include the extra turns.

## Example output

```
==== Summary (warm query turn, official cost) ====
Run                                    Cost USD      Wall       API   WarmRead
Run Claude with JetBrains Context        0.0421     00:34     00:22      24118
Run Claude without JetBrains Context     0.0298     00:25     00:15      24051
```

## Notes

- Two warm-ups (one per leg) are required: `jbcontext setup-agent` adds MCP tools and
  instructions, so the two legs have different cached prefixes and each must be warmed
  under its own configuration.
- The legs are isolated by a unique per-run marker (`--append-system-prompt`), so no waiting
  for cache TTL expiry is needed.
