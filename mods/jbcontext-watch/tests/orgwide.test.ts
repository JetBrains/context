import { expect, test } from 'claude-code/testing'

import {
  EMPTY_LEDGER,
  ZERO_COUNTS,
  classifyCall,
  describeEffects,
  describeTrail,
  describeTurnEffects,
  diffBadges,
  isGithubSearch,
  parseLocalOutcome,
  parseSearchOutput,
  reduce,
  remoteRead,
  trailOf,
} from '../hooks/effects'
import type { LedgerEvent, UseDetail } from '../hooks/effects'
import { placeRemoteHit, remoteUrlOf } from '../hooks/workspace'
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
  return { type: 'local', loop: 'main', seq, outcome, paths: [], patterns: [], label, source: 'github' }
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
