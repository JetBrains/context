# jbcontext-watch

A Claude Code mod that shows what `jbcontext` is doing in the repository you work in, and what its searches achieved.

## What it shows

| Where | What |
|---|---|
| Status line, always | Whether search can use the remote index, and once measured, the session's share of exploring done through jbcontext: `jbcontext · remote index ok · session: 4% of exploring via jbcontext`. Otherwise `jbcontext × repository not indexed` or `jbcontext × <reason>`. |
| Spinner, while a jbcontext call runs | The query, `Searching jbcontext: "where is the stats writer"…`, then briefly the result, `jbcontext: 12 hits in 1.4s`. |
| Band above the prompt, while Claude works | Once the turn has called jbcontext: `this turn: 14 exploration calls · 2 via jbcontext (12 hits)` and `jbcontext delivered: 1 found after empty greps · 2 at the exact lines`. Also `indexing...` during `jbcontext index`, index problems, and errors from the last hour. After the turn, it lists the searches that delivered; click one to jump to it. |
| Under a search's row | What that search achieved: `└ found after 3 empty greps · exact lines · 2 files changed`. ctrl+o shows how: the searches before it and the reads and edits of its hits. |
| Below the answer | After a turn that called jbcontext: `jbcontext · 2 calls, 4% of this session’s exploring tokens (8.1M in 51s)`. The last one stands as the session's summary. |
| `/jbcontext` pane | Index snapshots against HEAD, this session's figures and cost, today's tokens and $ saved in this repository, and the latest searches and errors. |

| Command | Does |
|---|---|
| `/jbcontext` | Opens the pane, or closes it when open |
| `/jbcontext close` | Closes the pane (also ctrl+x x) |
| `/jbcontext band` | Hides or shows the band |

## Search effects

A hit counts once Claude reads or edits its file after the search. Edits made with Claude's edit tools, `sed -i` and `perl -i` all count.

| Effect | When |
|---|---|
| found after N empty greps | grep, rg, find or git grep came up empty before the search found the file, and none of them found anything: two or more empty ones, or one that shares a word with the query. |
| found by meaning | No word of the query is in the file's path or snippet. |
| exact lines | A partial read or an edit landed within 10 lines of a hit. |
| N files changed | Two or more of the search's files were edited. |

The first two go only to the first search of the turn that listed the file, and only if Claude hadn't already seen the file that turn in a grep's output, a read or an edit. A search keeps collecting effects during its own turn and the next one; searches from before a `/clear` or `/resume` don't. Daily totals are kept per repository in the mod's store (`effects:<repository>`).

## Several repositories

**Umbrella folder.** A folder whose checkouts `jbcontext search` covers: those in its `.jbcontext.json` `repositories` list, or else the checkouts up to two levels down. Start Claude in the umbrella folder; started inside a checkout, the mod sees only that checkout. The repository Claude works in is the session's checkout; otherwise the ones it read or edited earlier in the turn, not counting hits it followed; otherwise the first one it edits. A hit in any other checkout shows the strongest of:

| Effect | When |
|---|---|
| changed in another repo | Its file was edited. |
| defined in another repo | A class, function or constant the hit defines shows up in code Claude adds, or was searched for with no result. |
| read in another repo | Its file was read. |

**Repositories not checked out.** These are hits of `jbcontext search --git-remote-url <repo>`, or of a repository that `.jbcontext.json` lists by URL only. They count as read once Claude opens them with `gh api repos/<owner>/<repo>/contents/<path>` or a GitHub file URL. "Defined" works from what that read printed, so the output must be raw text (`-H "Accept: application/vnd.github.raw"`). These hits come without line numbers, because the CLI has no checkout to take them from, so **exact lines** and **files changed** never apply to them. When `--git-remote-url` names a repository that is checked out here, its hits are that checkout's files. Opening one through GitHub counts as reading it, and "defined" works the same way.

**After GitHub searches.** A search also shows **found after N empty GitHub searches** when `gh search code|repos` or `gh api search/...` came up empty first. Only GitHub searches that covered the file's repository count: all of GitHub, or its owner or repository named by `--repo`, `--owner`, `repo:`, `org:` or `user:`. None of them may have found anything, and a single one must share a word with the query.

A search run outside the workspace, by `--project-path` or a leading `cd`, gets no credit. The mod follows `~` and `$HOME` in those paths as the shell does; a path behind any other variable, such as `$REPOS/billing`, gets no credit either, because where it points is unknown. The band counts cross-repo help as `N from another repo`; ctrl+o lists the files and, for **defined**, the names.

## Index status

The status line reports the remote index only: the snapshots `jbcontext index` uploaded, or the on-device index with `runtime.storage local`. `ok` means search can answer from a snapshot, whether it is HEAD's, an older commit's or another branch's. Search also covers commits not indexed yet and uncommitted edits, through the local overlay `jbcontext watch` keeps. `jbcontext status` doesn't report that overlay yet, so a snapshot of another commit is shown as a fact, not a warning.

## Where the data comes from

- Searches and errors: the CLI's local stats files, `$JBCONTEXT_HOME/stats/YYYY-MM-DD.json` (default `~/.jbcontext`), last 7 days. A search or error belongs to this repository when its recorded repository URL matches, or, when it records none, when it ran inside the session's directory. An error that records neither a repository nor a directory (an expired token, say) shows in every repository.
- Search effects: the output of each search, read from the file Claude Code saves it to when it is too large to show inline; and the output, reads and edits of the calls around it.
- Index status: `git rev-parse` and `jbcontext status --json-output`, at session start, every 2 minutes, and after `jbcontext index`.
- The turn's exploration: its tool calls as each ends, subagents' included; one refused never ran and does not count. An exploration call is a Read, Grep, Glob, LS, NotebookRead or LSP call, a shell command led by a read-only one (`grep`, `rg`, `find`, `ls`, `cat`, `head`, `sed -n`, `git log`/`show`/`grep`/`blame`, ...), or a jbcontext call: a jbcontext MCP tool or a shell `jbcontext search`/`repos`. A jbcontext call's hits and time come from the search event it writes to the stats files. A `repos` call counts as a call but adds no hits: it finds repositories, not code.
- This session, at the end of each turn once the session's transcripts show a jbcontext call (or while the pane is open): `jbcontext analyze --projects-dir <dir> --agent claude --min-tool-calls 0 --json-output`, `<dir>` a folder under `$TMPDIR/jbcontext-watch/` linking this session's transcript and each of its subagents' (as sessions of their own, the only way the CLI counts a subagent's tokens). Exploring tokens, time and cost are the CLI's Exploring phase; the session's cost is all its phases. The jbcontext part is the tokens billed for the responses that called a jbcontext MCP tool or ran `jbcontext search`/`repos` in a shell, a response that also called other tools split evenly among its calls: the same way the CLI bills a response to the phase of its tool calls.
- Savings: `jbcontext analyze --status --transcript <file> --json-output` for each of today's Claude transcripts of this directory (and `.claude/worktrees/*` under it), while the pane is open. Saved tokens count only sessions that used jbcontext and that the CLI has an eval-backed reduction for; the $ figure uses the Exploring-phase price from `jbcontext analyze --json-output`, taken once a day, and retried hourly when that run fails. A blended price across all agents and models: an estimate, not a bill.

Nothing leaves the machine beyond what `jbcontext` itself does.

## Install

At the prompt of a Claude Code terminal session:

```
/plugin install jbcontext-watch --marketplace JetBrains/context
```

Answer `y` to add the marketplace, then pick the user scope to load it in every session.

To run a local checkout for one session instead:

```bash
claude --plugin-dir /path/to/context/mods/jbcontext-watch
```

## Develop

```bash
claude plugin validate mods/jbcontext-watch
claude plugin test mods/jbcontext-watch
```

`tsconfig.json` extends `.claude-plugin/types/tsconfig.json`, which Claude Code writes (git-ignored) each time it loads the mod.
