import { expect, test } from 'claude-code/testing'

import {
  EMPTY_LEDGER,
  classifyCall,
  shellEdits,
  absolutePath,
  commandDir,
  expandHome,
  hasExpansion,
  ZERO_COUNTS,
  definitions,
  describeEffects,
  describeTrail,
  describeTurnEffects,
  diffBadges,
  introducedWords,
  parseSearchOutput,
  reduce,
  trailOf,
} from '../hooks/effects'
import type { LedgerEvent, UseDetail } from '../hooks/effects'
import { declaredEntries, placeHit, repoOfPath } from '../hooks/workspace'
import type { Workspace } from '../hooks/workspace'
import type { EffectCounts, JbLedger, SearchEffects } from '../types'

const UMBRELLA: Workspace = {
  root: '/u',
  cwdRepo: null,
  cwdDir: '',
  repos: [
    { name: 'service-a', dir: 'service-a', key: 'github.com/acme/service-a', isLocal: true },
    { name: 'lib-c', dir: 'libs/lib-c', key: 'github.com/acme/lib-c', isLocal: true },
    { name: 'billing', dir: '', key: 'github.com/acme/billing', isLocal: false },
  ],
}

// `jbcontext search` from the umbrella root: a section per repository, paths from the root.
const UMBRELLA_OUTPUT = [
  'Searched revisions: service-a@1a2b3c4d5e6f, lib-c@9f8e7d6c5b4a',
  '',
  '1. service-a: File: service-a/src/Client.kt',
  '  Content:',
  '      10| class Client(private val http: HttpClient) {',
  '      11|     fun send(request: Request) = http.post(request)',
  '',
  '---',
  '',
  '1. lib-c: File: libs/lib-c/src/RetryBackoff.kt',
  '  Content:',
  '       5| class RetryBackoff(val baseDelayMs: Long, val maxAttempts: Int) {',
  '       6|     fun nextDelay(attempt: Int): Long = baseDelayMs * attempt',
  '',
  '2. lib-c: File: libs/lib-c/src/RetryDefaults.kt',
  '  Content:',
  '      20| val policy = RetryConfig(baseDelayMs = 100, maxAttempts = 3, jitterRatio = 0.2)',
  '',
  '---',
  '',
  '## Repository: billing',
  '',
  'No results found. The repository is not indexed.',
].join('\n')

const READ: UseDetail = { kind: 'read', start: 1, end: 40, isPartial: true }
const EDIT: UseDetail = { kind: 'edit', hunks: [{ start: 10, end: 10 }], oldLines: [] }

function search(id: string, query: string, cwdRepo: string | null = null): LedgerEvent {
  const hits = parseSearchOutput(UMBRELLA_OUTPUT)!.hits.map(hit => placeHit(hit, UMBRELLA))
  return { type: 'search', id, loop: 'main', doneSeq: 10, query, hits, repoKey: null, cwdRepo }
}

function use(path: string, detail: UseDetail, startSeq: number, words?: string[]): LedgerEvent {
  return { type: 'use', path, startSeq, doneSeq: startSeq + 1, detail, repo: repoOfPath(UMBRELLA, path)?.name ?? null, words }
}

function run(events: LedgerEvent[]) {
  let ledger: JbLedger = reduce(EMPTY_LEDGER, { type: 'turn' }).ledger
  let badges: Record<string, SearchEffects> = {}
  let counts: EffectCounts = ZERO_COUNTS
  const seen: (string | null)[] = []
  for (const event of events) {
    const result = reduce(ledger, event)
    ledger = result.ledger
    const diff = diffBadges(badges, ledger, result.changed)
    badges = diff.badges
    counts = { ...counts, crossRepo: counts.crossRepo + diff.delta.crossRepo }
    seen.push(badges.s ? describeEffects(badges.s) : null)
  }
  return { ledger, badges, counts, seen }
}

test('a workspace places hits: a checkout by its label, root-relative paths, remote-only ones as remote hits', () => {
  const [client, backoff] = parseSearchOutput(UMBRELLA_OUTPUT)!.hits.map(hit => placeHit(hit, UMBRELLA))
  expect(client).toMatchObject({ label: null, path: 'service-a/src/Client.kt', inRepo: 'service-a' })
  expect(backoff).toMatchObject({ label: null, path: 'libs/lib-c/src/RetryBackoff.kt', inRepo: 'lib-c' })
  // `--json-output` labels by the remote URL and names paths from the repository's root.
  const json = placeHit({ path: 'src/X.kt', label: 'https://github.com/acme/lib-c.git', start: 1, lines: 1, isTruncated: false, snippet: [] }, UMBRELLA)
  expect(json).toMatchObject({ label: null, path: 'libs/lib-c/src/X.kt', inRepo: 'lib-c' })
  // An absolute path (a checkout outside the session's directory) made root-relative.
  expect(placeHit({ path: '/u/service-a/src/Y.kt', label: 'service-a', start: null, lines: 0, isTruncated: false, snippet: [] }, UMBRELLA)).toMatchObject({ path: 'service-a/src/Y.kt' })
  // A remote-only repository has no files here: its hits are read through GitHub.
  expect(placeHit({ path: 'src/Z.kt', label: 'billing', start: null, lines: 0, isTruncated: false, snippet: [] }, UMBRELLA)).toMatchObject({
    label: 'github.com/acme/billing',
    path: 'src/Z.kt',
    inRepo: 'billing',
    remote: 'github.com/acme/billing',
  })
  // A session inside a checkout gets paths from that checkout's root.
  const inside: Workspace = { ...UMBRELLA, root: '/u', cwdDir: 'service-a/src', cwdRepo: 'service-a' }
  expect(placeHit({ path: 'src/A.kt', label: 'service-a', start: null, lines: 0, isTruncated: false, snippet: [] }, inside)).toMatchObject({ path: 'service-a/src/A.kt' })
  // Run from inside one checkout, the CLI searches it alone: no labels, paths from its root.
  expect(placeHit({ path: 'src/B.kt', label: null, start: null, lines: 0, isTruncated: false, snippet: [] }, UMBRELLA, 'libs/lib-c/src')).toMatchObject({ path: 'libs/lib-c/src/B.kt', inRepo: 'lib-c' })
  expect(repoOfPath(UMBRELLA, 'libs/lib-c/README.md')?.name).toBe('lib-c')
  expect(repoOfPath(UMBRELLA, 'docs/x.md')).toBeNull()
})

test('a repositories list: paths, URLs and pinned entries; paths leaving the root dropped', () => {
  expect(declaredEntries({ repositories: ['service-a', 'git@github.com:acme/billing.git', { path: 'libs/lib-c', gitRemoteUrl: 'https://github.com/acme/lib-c' }, '../outside', '/abs'] })).toEqual([
    { path: 'service-a', url: null },
    { path: null, url: 'git@github.com:acme/billing.git' },
    { path: 'libs/lib-c', url: 'https://github.com/acme/lib-c' },
  ])
  expect(declaredEntries({ search: {} })).toBeNull()
  expect(declaredEntries({ repositories: [] })).toEqual([])
})

test('definitions and introduced words: distinctive names only, those already in the file left out', () => {
  expect(definitions(['class RetryBackoff(val baseDelayMs: Long) {', 'fun nextDelay(a: Int) = 1', 'def run():', 'func (r *Repo) LoadAll() {', 'internal const val MAX_SEARCHED_REPOSITORIES = 12', 'export const retryLimit = 3'])).toEqual(['RetryBackoff', 'nextDelay', 'LoadAll', 'MAX_SEARCHED_REPOSITORIES', 'retryLimit'])
  // A data class's properties and a local variable define nothing others name.
  expect(definitions(['data class DiscoveredRepository(', 'val remoteUrl: String,', 'val isPresentLocally: Boolean = true,', 'val repositoryId = ids.of(remoteUrl)'])).toEqual(['DiscoveredRepository'])
  // A comment's mention is not a use.
  expect(introducedWords('// Mirrors DiscoveredRepository in the CLI\ntype CliRepository = { remoteUrl: string } /* see DiscoveredRepository */', '')).toEqual(['CliRepository', 'remoteUrl'])
  expect(introducedWords('val b = RetryBackoff(baseDelayMs = 1)\nclient.send(b)', 'class Client { val client = Http() }')).toEqual(['RetryBackoff', 'baseDelayMs', 'send'])
})

test('umbrella: a hit in another checkout read, then its definition used here, then changed there; the badge shows the strongest', () => {
  const { seen, counts, ledger, badges } = run([
    // Working in service-a before the search: that is home.
    use('service-a/src/Main.kt', READ, 1),
    search('s', 'how do retries back off between attempts'),
    use('libs/lib-c/src/RetryBackoff.kt', READ, 11),
    use('service-a/src/Client.kt', EDIT, 13, ['RetryBackoff', 'nextDelay']),
    use('libs/lib-c/src/RetryBackoff.kt', EDIT, 15),
  ])
  expect(seen[2]).toMatch(/^└ read in another repo \(lib-c\)/)
  expect(seen[3]).toMatch(/^└ defined in another repo \(lib-c\)/)
  expect(seen[4]).toMatch(/^└ changed in another repo \(lib-c\)/)
  expect(counts.crossRepo).toBe(1)
  expect(describeTurnEffects({ ...ZERO_COUNTS, crossRepo: 1 })).toBe('jbcontext delivered: 1 from another repo')
  expect(badges.s?.cross).toEqual({ level: 'changed', repos: ['lib-c'] })

  const lines = describeTrail(trailOf(ledger.searches.find(one => one.id === 's')!))
  expect(lines.filter(line => line.kind === 'cross')).toEqual([
    { kind: 'cross', mark: '↔', text: 'libs/lib-c/src/RetryBackoff.kt', note: 'changed in another repo (lib-c)' },
  ])
})

test('umbrella: with nothing read before the search, the first edit is home; identifiers merely shared give nothing', () => {
  const shared = run([
    search('s', 'retry configuration defaults'),
    use('service-a/src/Main.kt', EDIT, 11, ['baseDelayMs', 'maxAttempts']),
  ])
  expect(shared.ledger.firstEdit).toBe('service-a')
  expect(shared.badges.s?.cross ?? null).toBeNull()
  const { seen, ledger } = run([
    search('s', 'retry configuration defaults'),
    use('service-a/src/Main.kt', EDIT, 11, ['RetryBackoff']),
  ])
  expect(seen[1]).toMatch(/^└ defined in another repo \(lib-c\)/)
  const lines = describeTrail(trailOf(ledger.searches[0]!))
  expect(lines.filter(line => line.kind === 'cross').map(line => `${line.text}: ${line.note}`)).toEqual([
    'libs/lib-c/src/RetryBackoff.kt: defines RetryBackoff, now used in service-a/src/Main.kt',
  ])
})

test('umbrella: a name grep could not find here, defined in another checkout the agent then read', () => {
  const { seen, ledger } = run([
    use('service-a/src/Main.kt', READ, 1),
    { type: 'local', loop: 'main', seq: 2, outcome: 'empty', paths: [], patterns: ['RetryBackoff'], id: 'g', label: 'rg -n "RetryBackoff" service-a' },
    search('s', 'how do retries back off between attempts'),
    use('libs/lib-c/src/RetryBackoff.kt', READ, 11),
  ])
  expect(seen[3]).toMatch(/^└ defined in another repo \(lib-c\)/)
  expect(describeTrail(trailOf(ledger.searches[0]!)).find(line => line.kind === 'cross')?.note).toBe('defines RetryBackoff, where searches for it came up empty')
})

test('one repository, or uses in the home checkout only: no cross-repo effect', () => {
  // The session inside service-a: its own hits are home.
  const { badges } = run([
    search('s', 'how do retries back off between attempts', 'service-a'),
    use('service-a/src/Client.kt', READ, 11),
  ])
  expect(badges.s?.cross ?? null).toBeNull()
  // Nothing read or edited yet, and no edit to take as home.
  const unhomed = run([search('s', 'how do retries back off between attempts'), use('libs/lib-c/src/RetryBackoff.kt', READ, 11)])
  expect(unhomed.badges.s?.cross ?? null).toBeNull()
})

test("a call's directory: a leading cd, relative to the shell's own, else the shell's", () => {
  expect(commandDir('cd jaip_1 && jbcontext search "x"', '/u')).toBe('/u/jaip_1')
  expect(commandDir('cd /u && rg x', '/u/jaip_1/src')).toBe('/u')
  expect(commandDir('rg x', '/u/jaip_1')).toBe('/u/jaip_1')
  expect(absolutePath('../lib/a.kt', '/u/jaip_1/src')).toBe('/u/jaip_1/lib/a.kt')
})

test('a path the shell expands: the home directory followed, any other expansion left unknown', () => {
  // The command as written, before the shell expanded it.
  expect(expandHome('~/billing', '/home/dev')).toBe('/home/dev/billing')
  expect(expandHome('~', '/home/dev/')).toBe('/home/dev')
  expect(expandHome('$HOME/billing', '/home/dev')).toBe('/home/dev/billing')
  expect(expandHome('${HOME}/billing', '/home/dev')).toBe('/home/dev/billing')
  expect(expandHome('$HOMEDIR/billing', '/home/dev')).toBe('$HOMEDIR/billing')
  expect(expandHome('a~b/~', '/home/dev')).toBe('a~b/~')
  expect(expandHome('~/billing', null)).toBe('~/billing')
  // A `$` in the home directory is a character, not a replacement pattern.
  expect(expandHome('~/x', '/home/$&')).toBe('/home/$&/x')
  expect(commandDir('cd ~/billing && jbcontext search "x"', '/home/dev/widgets', '/home/dev')).toBe('/home/dev/billing')
  // What is left after expanding is unknown: where it points, the mod can't tell.
  expect(hasExpansion('/home/dev/widgets/~user/billing')).toBe(true)
  expect(hasExpansion('/home/dev/widgets/$REPOS/billing')).toBe(true)
  expect(hasExpansion('/home/dev/widgets/`pwd`/billing')).toBe(true)
  expect(hasExpansion('/home/dev/billing')).toBe(false)
  expect(hasExpansion('/home/dev/a~b')).toBe(false)
})

test('following a hit into another checkout does not make it home: a later search there still counts', () => {
  const { badges } = run([
    use('service-a/src/Main.kt', READ, 1),
    search('first', 'how do retries back off between attempts'),
    use('libs/lib-c/src/RetryBackoff.kt', READ, 11),
    { ...search('s', 'retry configuration defaults'), doneSeq: 20 } as LedgerEvent,
    use('libs/lib-c/src/RetryDefaults.kt', READ, 21),
  ])
  expect(badges.first?.cross).toEqual({ level: 'read', repos: ['lib-c'] })
  expect(badges.s?.cross).toEqual({ level: 'read', repos: ['lib-c'] })
})

test("copying another checkout's data class fields here is no effect, even with a comment naming the class", () => {
  const output = [
    '1. lib-c: File: libs/lib-c/src/DiscoveredRepository.kt',
    '  Content:',
    '       5| data class DiscoveredRepository(',
    '       6|     val remoteUrl: String,',
    '       7|     val repositoryId: String,',
    '       8|     val isPresentLocally: Boolean = true,',
    '       9| )',
  ].join('\n')
  const hits = parseSearchOutput(output)!.hits.map(hit => placeHit(hit, UMBRELLA))
  const words = introducedWords(
    '// Mirrors DiscoveredRepository in lib-c.\nexport type CliRepository = { remoteUrl: string; repositoryId: string; isPresentLocally: boolean }',
    'export const MAX_REPOS = 32',
  )
  const { badges } = run([
    use('service-a/src/Main.kt', READ, 1),
    { type: 'search', id: 's', loop: 'main', doneSeq: 10, query: 'discovered repository fields', hits, repoKey: null, cwdRepo: null },
    use('service-a/src/workspace.ts', EDIT, 11, words),
  ])
  expect(badges.s?.cross ?? null).toBeNull()
})

test("a search homed by its turn's first edit keeps that home: the next turn's first edit elsewhere does not flip it", () => {
  const { badges } = run([
    search('s', 'how do retries back off between attempts'),
    use('libs/lib-c/src/RetryBackoff.kt', EDIT, 11),
    { type: 'turn' },
    use('service-a/src/Main.kt', EDIT, 13, ['Unrelated']),
    use('libs/lib-c/src/RetryBackoff.kt', READ, 15),
  ])
  expect(badges.s?.cross ?? null).toBeNull()
})

test('in-place shell edits are edits: perl -i and sed -i, each file with the line its script names', () => {
  const perl = `cd /u && perl -i -pe 'print "// note\\n" if $. == 19' a/Exec.kt && perl -i -pe 'print "    // note\\n" if $. == 177' b/ExecTest.kt`
  expect(classifyCall('Bash', { command: perl })).toBe('edit')
  expect(shellEdits(perl)).toEqual([
    { path: 'a/Exec.kt', line: 19 },
    { path: 'b/ExecTest.kt', line: 177 },
  ])
  expect(shellEdits("sed -i '' '12i\\\n// note' src/A.kt")).toEqual([{ path: 'src/A.kt', line: 12 }])
  expect(shellEdits("sed -i.bak -e 's/old/new/' src/B.kt src/C.kt")).toEqual([
    { path: 'src/B.kt', line: null },
    { path: 'src/C.kt', line: null },
  ])
  // Printing is reading, not editing.
  expect(classifyCall('Bash', { command: "sed -n '5,9p' src/A.kt" })).toBe('read')
  expect(classifyCall('Bash', { command: "perl -ne 'print if /x/' src/A.kt" })).toBeNull()
})
