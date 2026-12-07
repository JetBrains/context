import { expect, test } from 'claude-code/testing'

import {
  EMPTY_LEDGER,
  ZERO_COUNTS,
  classifyCall,
  describeEffects,
  describeTrail,
  describeTurnEffects,
  diffBadges,
  githubCovers,
  githubSearchOf,
  isGithubSearch,
  parseLocalOutcome,
  parseSearchOutput,
  reduce,
  remoteRead,
  shellWords,
  trailOf,
} from '../hooks/effects'
import type { LedgerEvent, UseDetail } from '../hooks/effects'
import { placeHit, placeRemoteHit, projectPathOf, remoteUrlOf } from '../hooks/workspace'
import type { Workspace } from '../hooks/workspace'
import type { EffectCounts, JbLedger, SearchEffects } from '../types'

// A session inside one checkout; the org-wide search reaches a repository not checked out.
const SINGLE: Workspace = {
  root: '/w',
  cwdRepo: 'widgets',
  cwdDir: '',
  repos: [{ name: 'widgets', dir: '', key: 'github.com/acme/widgets', isLocal: true }],
}

// `jbcontext search --git-remote-url` of a repository not checked out here: the single-repo
// format, no labels, paths from that repo's root, and no snippets (the CLI has no files to
// read them from).
const REMOTE_OUTPUT = [
  'Searched revision: 3f2c1ab9d0e1',
  '',
  '1. File: src/billing/RetryBackoff.kt',
  '',
  '2. File: src/billing/Charge.kt',
].join('\n')

// What `gh api .../contents/src/billing/RetryBackoff.kt -H "Accept: application/vnd.github.raw"` prints.
const BACKOFF_SOURCE = ['package acme.billing', '', 'class RetryBackoff(private val baseDelayMs: Long) {', '    fun nextDelay(attempt: Int): Long = baseDelayMs shl attempt', '}']

const URL = 'https://github.com/acme/billing.git'

function remoteSearch(id: string, doneSeq: number): LedgerEvent {
  const hits = parseSearchOutput(REMOTE_OUTPUT)!.hits.map(hit => placeRemoteHit(hit, URL, SINGLE))
  return { type: 'search', id, loop: 'main', doneSeq, query: 'retry delay between billing attempts', hits, repoKey: 'github.com/acme/widgets', cwdRepo: 'widgets' }
}

function remoteUse(path: string, startSeq: number, start = 1, end = 40): LedgerEvent {
  const detail: UseDetail = { kind: 'read', start, end, isPartial: true }
  return { type: 'use', path, startSeq, doneSeq: startSeq + 1, detail, tool: 'gh', remote: 'github.com/acme/billing', lines: BACKOFF_SOURCE }
}

function github(outcome: 'empty' | 'found', seq: number, label = 'gh search code "retry delay" --owner acme'): LedgerEvent {
  return { type: 'local', loop: 'main', seq, outcome, paths: [], patterns: [], label, source: 'github', github: githubSearchOf(label)! }
}

function run(events: LedgerEvent[]) {
  let ledger: JbLedger = reduce(EMPTY_LEDGER, { type: 'turn' }).ledger
  let badges: Record<string, SearchEffects> = {}
  let counts: EffectCounts = ZERO_COUNTS
  for (const event of events) {
    const result = reduce(ledger, event)
    ledger = result.ledger
    const diff = diffBadges(badges, ledger, result.changed)
    badges = diff.badges
    counts = { ...counts, crossRepo: counts.crossRepo + diff.delta.crossRepo, afterGithub: counts.afterGithub + diff.delta.afterGithub }
  }
  return { ledger, badges, counts }
}

test('a remote read: gh api contents (lines from sed or head), a GitHub blob URL with #L lines, a raw URL', () => {
  const api = { command: `gh api "repos/Acme/billing/contents/src/billing/Retry%20Backoff.kt?ref=main" -H "Accept: application/vnd.github.raw" | sed -n '10,40p'` }
  expect(classifyCall('Bash', api)).toBe('read')
  expect(remoteRead('Bash', api)).toEqual({ key: 'github.com/acme/billing', path: 'src/billing/Retry Backoff.kt', start: 10, end: 40, isPartial: true })
  expect(remoteRead('Bash', { command: 'gh api repos/acme/billing/contents/src/A.kt --jq .content | base64 -d | head -n 30' })).toMatchObject({ start: 1, end: 30, isPartial: true })
  expect(remoteRead('Bash', { command: 'gh api repos/acme/billing/contents/src/A.kt' })).toMatchObject({ path: 'src/A.kt', isPartial: false })
  expect(remoteRead('WebFetch', { url: 'https://github.com/acme/billing/blob/main/src/A.kt#L5-L9', prompt: 'x' })).toEqual({ key: 'github.com/acme/billing', path: 'src/A.kt', start: 5, end: 9, isPartial: true })
  expect(remoteRead('WebFetch', { url: 'https://raw.githubusercontent.com/acme/billing/main/src/A.kt', prompt: 'x' })).toMatchObject({ path: 'src/A.kt', isPartial: false })
  expect(classifyCall('WebFetch', { url: 'https://example.com/a', prompt: 'x' })).toBeNull()
  expect(classifyCall('Bash', { command: 'gh repo view acme/billing' })).toBeNull()
})

test("GitHub searches: gh search code|repos and gh api search; empty as gh prints it piped, on a terminal, as JSON", () => {
  expect(isGithubSearch('gh search code "RetryBackoff" --owner acme')).toBe(true)
  expect(isGithubSearch('gh search repos billing --owner acme --json name')).toBe(true)
  expect(isGithubSearch('gh api "search/code?q=RetryBackoff+org:acme"')).toBe(true)
  expect(isGithubSearch('gh search issues flaky')).toBe(false)
  expect(classifyCall('Bash', { command: 'gh search code RetryBackoff' })).toBe('local')
  for (const text of ['', 'no code results matched your search', '[]', '{"total_count":0,"incomplete_results":false,"items":[]}']) {
    expect(parseLocalOutcome('Bash', { command: 'gh search code x' }, text, false).outcome).toBe('empty')
  }
  expect(parseLocalOutcome('Bash', { command: 'gh search code x' }, 'acme/billing:src/A.kt: class RetryBackoff', false).outcome).toBe('found')
})

test("a search's own trailing echo/printf output is none of its results", () => {
  const outcome = (command: string, text: string) => parseLocalOutcome('Bash', { command }, text, false).outcome
  expect(outcome('gh search code "retry delay" --owner acme; echo "exit=$?"', 'exit=0\n')).toBe('empty')
  expect(outcome('gh search code retry; echo $?', '0')).toBe('empty')
  expect(outcome('gh search code retry; echo ---; echo "rc: ${PIPESTATUS[0]}"', '---\nrc: 0')).toBe('empty')
  expect(outcome('gh search code retry; printf "exit=%d\\n" $?', 'exit=0')).toBe('empty')
  expect(outcome("rg Retry src; printf 'exit=%d\\n' $?", 'exit=1')).toBe('empty')
  expect(outcome('rg Retry src; echo -e "---\\nexit=$?"', '---\nexit=1')).toBe('empty')
  expect(outcome('rg Retry src; echo "count: $(rg -c Retry src)"', 'count: ')).toBe('empty')
  expect(outcome('rg Retry src && echo done', 'done')).toBe('empty')
  expect(outcome('rg Retry src || echo "no matches"', 'no matches')).toBe('empty')
  // Results stay results: an echo strips only its own last lines, and a bare expansion, which could print anything, none.
  expect(outcome('gh search code retry; echo "exit=$?"', 'acme/billing:src/A.kt: class RetryBackoff\nexit=0')).toBe('found')
  expect(outcome('rg Retry src; echo $x', 'src/A.kt:3:Retry')).toBe('found')
  expect(outcome('rg -l Retry src; echo "$f.kt"', 'src/A.kt\nsrc/B.kt')).toBe('found')
  expect(outcome('rg Retry src | wc -l; echo $?', '5\n0')).toBe('found')
})

test("the exit code a trailing echo reports: an error is no empty search; gh's exit 1 always an error", () => {
  const outcome = (command: string, text: string, isError = false) => parseLocalOutcome('Bash', { command }, text, isError).outcome
  expect(outcome('rg "a(" src 2>/dev/null; echo "exit=$?"', 'exit=2')).toBe('failed')
  expect(outcome('rg Retry src; echo "exit=$?"', 'exit=1')).toBe('empty')
  expect(outcome('gh search code retry --owner acme 2>/dev/null; echo "exit=$?"', 'exit=1')).toBe('failed')
  expect(outcome('gh search code retry --owner acme 2>&1; echo "exit=$?"', 'HTTP 401: Bad credentials (https://api.github.com/search/code)\nexit=1')).toBe('failed')
  // After a pipe `$?` is the last command's, which says nothing of the search.
  expect(outcome('gh search code retry | head -5; echo "exit=$?"', 'exit=1')).toBe('empty')
  // gh's errors without an exit code to read, and its bare exit 1, which for grep means no match.
  expect(outcome('gh search code retry 2>&1 | head -20', 'HTTP 403: API rate limit exceeded for user ID 1.')).toBe('failed')
  expect(outcome('gh search code retry', 'To get started with GitHub CLI, please run:  gh auth login')).toBe('failed')
  expect(outcome('gh search code retry 2>/dev/null', 'Exit code 1', true)).toBe('failed')
  expect(outcome('grep -rn Retry src', 'Exit code 1', true)).toBe('empty')
  // A redirection to a descriptor splits no command.
  expect(shellWords('gh search code retry 2>&1; echo "exit=$?"')).toEqual([['gh', 'search', 'code', 'retry', '2>&1'], ['echo', 'exit=$?']])
  expect(shellWords('rg x &>/dev/null & echo ok')).toEqual([['rg', 'x', '&>/dev/null'], ['echo', 'ok']])
})

test('a --git-remote-url search: its hits remote unless a checkout here is that repository', () => {
  expect(remoteUrlOf('jbcontext search --git-remote-url "github.com/acme/billing" --json-output --limit 10 "retry"')).toBe('github.com/acme/billing')
  expect(remoteUrlOf('jbcontext search --git-remote-url=github.com/acme/billing "retry"')).toBe('github.com/acme/billing')
  const [hit] = parseSearchOutput(REMOTE_OUTPUT)!.hits
  expect(placeRemoteHit(hit!, URL, SINGLE)).toMatchObject({ label: 'github.com/acme/billing', remote: 'github.com/acme/billing', inRepo: 'billing', path: 'src/billing/RetryBackoff.kt' })
  const umbrella: Workspace = { ...SINGLE, cwdRepo: null, repos: [{ name: 'billing', dir: 'billing', key: 'github.com/acme/billing', isLocal: true }] }
  expect(placeRemoteHit(hit!, URL, umbrella)).toMatchObject({ label: null, path: 'billing/src/billing/RetryBackoff.kt', inRepo: 'billing' })
})

test('org-wide: an empty GitHub search, a remote hit read through gh at its lines, then its class used here', () => {
  const { badges, counts, ledger } = run([
    github('empty', 1),
    remoteSearch('s', 10),
    remoteUse('src/billing/RetryBackoff.kt', 11, 1, 40),
  ])
  expect(describeEffects(badges.s!)).toBe('↳ read in another repo (billing) · found after 1 empty GitHub search')
  // A use of a name the file Claude read defines, in an edit of this checkout.
  const after = run([
    github('empty', 1),
    remoteSearch('s', 10),
    remoteUse('src/billing/RetryBackoff.kt', 11, 1, 40),
    { type: 'use', path: 'src/Client.kt', startSeq: 13, doneSeq: 14, detail: { kind: 'edit', hunks: [], oldLines: [] }, repo: 'widgets', words: ['RetryBackoff'] },
  ])
  expect(describeEffects(after.badges.s!)).toMatch(/^↳ defined in another repo \(billing\) · found after 1 empty GitHub search/)
  expect(counts).toMatchObject({ crossRepo: 1, afterGithub: 1 })
  expect(describeTurnEffects({ ...ZERO_COUNTS, crossRepo: 1, afterGithub: 1 })).toBe('jbcontext delivered: 1 found after empty GitHub searches · 1 from another repo')

  const lines = describeTrail(trailOf(ledger.searches[0]!))
  expect(lines.map(line => `${line.mark} ${line.text} | ${line.note}`)).toEqual([
    '✗ gh search code "retry delay" --owner acme | nothing found',
    '● jbcontext search "retry delay between billing attempts" | 2 hits in 2 files',
    '▸ gh billing:src/billing/RetryBackoff.kt:1-40 | hit #1',
    '⇄ billing:src/billing/RetryBackoff.kt | read in another repo (billing)',
  ])
})

test('org-wide: a GitHub search that found something, or a remote hit nobody opened, gives nothing', () => {
  const found = run([github('found', 1), remoteSearch('s', 10), remoteUse('src/billing/RetryBackoff.kt', 11)])
  expect(found.badges.s?.afterGithub ?? 0).toBe(0)
  const unopened = run([github('empty', 1), remoteSearch('s', 10)])
  expect(unopened.badges.s).toBeUndefined()
  // A local file of the same path is not the remote one.
  const local = run([remoteSearch('s', 10), { type: 'use', path: 'src/billing/RetryBackoff.kt', startSeq: 11, doneSeq: 12, detail: { kind: 'read', start: 1, end: 40, isPartial: true }, repo: 'widgets' }])
  expect(local.badges.s).toBeUndefined()
})

test('org-wide: the class GitHub search could not find, defined in the remote hit the agent read', () => {
  const { badges, ledger } = run([github('empty', 1, 'gh search code "RetryBackoff" --owner acme'), remoteSearch('s', 10), remoteUse('src/billing/RetryBackoff.kt', 11)])
  expect(badges.s?.cross).toEqual({ level: 'defined', repos: ['billing'] })
  expect(describeTrail(trailOf(ledger.searches[0]!)).find(line => line.kind === 'cross')?.note).toBe('defines RetryBackoff, where searches for it came up empty')
})

test('org-wide: a remote hit nobody read defines nothing (it has no snippet); one read through gh does', () => {
  const unread = run([remoteSearch('s', 10), { type: 'use', path: 'src/Client.kt', startSeq: 11, doneSeq: 12, detail: { kind: 'edit', hunks: [], oldLines: [] }, repo: 'widgets', words: ['RetryBackoff'] }])
  expect(unread.badges.s).toBeUndefined()
  const read = run([
    remoteSearch('s', 10),
    remoteUse('src/billing/RetryBackoff.kt', 11),
    { type: 'use', path: 'src/Client.kt', startSeq: 13, doneSeq: 14, detail: { kind: 'edit', hunks: [], oldLines: [] }, repo: 'widgets', words: ['RetryBackoff'] },
  ])
  expect(describeEffects(read.badges.s!)).toBe('↳ defined in another repo (billing)')
})

test('a GitHub search: what it looked for, and where', () => {
  expect(githubSearchOf('gh search code "retry delay" --owner acme')).toEqual({ query: 'retry delay', scope: { repos: [], owners: ['acme'] } })
  expect(githubSearchOf('gh search code RetryBackoff -R Acme/Billing --language kotlin --limit 5 2>/dev/null')).toEqual({
    query: 'RetryBackoff',
    scope: { repos: ['acme/billing'], owners: [] },
  })
  expect(githubSearchOf('gh search code backoff repo:acme/billing org:other --json path')).toEqual({
    query: 'backoff',
    scope: { repos: ['acme/billing'], owners: ['other'] },
  })
  expect(githubSearchOf('gh api "search/code?q=retry+delay+org%3Aacme" | jq .total_count')).toEqual({ query: 'retry delay', scope: { repos: [], owners: ['acme'] } })
  expect(githubSearchOf("gh api -X GET search/code -f q='retry user:acme'")).toEqual({ query: 'retry', scope: { repos: [], owners: ['acme'] } })
  // None named: all of GitHub.
  expect(githubSearchOf('gh search code "retry delay"')?.scope).toBe(null)
  expect(githubCovers(null, 'github.com/acme/billing')).toBe(true)
  expect(githubCovers({ repos: [], owners: ['acme'] }, 'github.com/acme/billing')).toBe(true)
  expect(githubCovers({ repos: ['acme/billing'], owners: [] }, 'github.com/acme/widgets')).toBe(false)
  expect(githubCovers({ repos: [], owners: ['acme'] }, null)).toBe(false)
  expect(projectPathOf('jbcontext search --project-path "../billing" "q"')).toBe('../billing')
  expect(projectPathOf('jbcontext search --project-path=../billing "q"')).toBe('../billing')
})

test('found after empty GitHub searches only where they looked, and for one alone only on the same subject', () => {
  const badge = (events: LedgerEvent[]) => run(events).badges.s?.afterGithub ?? 0
  const read = remoteUse('src/billing/RetryBackoff.kt', 11)
  expect(badge([github('empty', 1, 'gh search code "retry delay" --owner other-org'), remoteSearch('s', 10), read])).toBe(0)
  expect(badge([github('empty', 1, 'gh search code "retry delay" --repo acme/widgets'), remoteSearch('s', 10), read])).toBe(0)
  expect(badge([github('empty', 1, 'gh search code "retry delay" --repo acme/billing'), remoteSearch('s', 10), read])).toBe(1)
  expect(badge([github('empty', 1, 'gh search code "retry delay"'), remoteSearch('s', 10), read])).toBe(1)
  // One empty search on another subject is no hunt for the file; two are.
  expect(badge([github('empty', 1, 'gh search code "oauth token" --owner acme'), remoteSearch('s', 10), read])).toBe(0)
  expect(badge([github('empty', 1, 'gh search code oauth --owner acme'), github('empty', 2, 'gh search code token --owner acme'), remoteSearch('s', 10), read])).toBe(2)
  // A search elsewhere that found something does not count against it.
  expect(badge([github('found', 1, 'gh search code retry --owner other'), github('empty', 2), remoteSearch('s', 10), read])).toBe(1)
  // A local hit: the session's repository is what the search must have covered.
  const hits = parseSearchOutput('1. File: src/Charge.kt\nContent:\n    12| class Charge(val amount: Long) {')!.hits
  const local: LedgerEvent = { type: 'search', id: 's', loop: 'main', doneSeq: 10, query: 'retry delay of a charge', hits, repoKey: 'github.com/acme/widgets' }
  const localRead: LedgerEvent = { type: 'use', path: 'src/Charge.kt', startSeq: 11, doneSeq: 12, detail: { kind: 'read', start: 1, end: 40, isPartial: true }, tool: 'Read' }
  expect(badge([github('empty', 1, 'gh search code "retry delay" --owner other-org'), local, localRead])).toBe(0)
  expect(badge([github('empty', 1, 'gh search code "retry delay" --owner acme'), local, localRead])).toBe(1)
})

test('a URL-only repository of the umbrella: its hit read through GitHub is read in another repo', () => {
  const umbrella: Workspace = {
    root: '/u',
    cwdRepo: null,
    cwdDir: '',
    repos: [
      { name: 'widgets', dir: 'widgets', key: 'github.com/acme/widgets', isLocal: true },
      { name: 'billing', dir: '', key: 'github.com/acme/billing', isLocal: false },
    ],
  }
  const output = '1. billing: File: src/billing/RetryBackoff.kt\n  Content:\n      3| class RetryBackoff(private val baseDelayMs: Long) {'
  const hits = parseSearchOutput(output)!.hits.map(hit => placeHit(hit, umbrella))
  const search: LedgerEvent = { type: 'search', id: 's', loop: 'main', doneSeq: 10, query: 'retry delay', hits, repoKey: null, cwdRepo: null }
  const { badges } = run([search, remoteUse('src/billing/RetryBackoff.kt', 11)])
  expect(describeEffects(badges.s!)).toMatch(/^↳ read in another repo \(billing\)/)
})
