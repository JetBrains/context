// A search's hit counts once it is used: its file read or edited after the search
// finished. Four effects are credited to a search:
//  1. afterEmpty  - local searches came up empty, then it found a file that got used;
//  2. byMeaning   - a used file shares no word with the query;
//  3. exactLines  - a read or an edit landed on the lines it pointed at;
//  4. filesChanged - several of its files got edited.
// 1 and 2 claim a discovery, so they go only to the first search of the turn that
// listed the file and only when the turn had not seen the file before; 3 and 4 go to
// every search that held it.

import type {
  CrossLevel,
  EffectCounts,
  GithubScope,
  GithubSearch,
  HitFile,
  HitRange,
  HitUse,
  JbLedger,
  LoopWindow,
  SearchEffects,
  SearchRecord,
  SearchTrail,
  TrailLocal,
  TrailUse,
} from '../types'
import { commandSegments, isJbcontextSearch, normalizeRepo, repoName } from './model'

export type CallRole = 'search' | 'local' | 'read' | 'edit'

const LOCAL_SEARCH_COMMANDS = new Set(['grep', 'egrep', 'fgrep', 'rg', 'ag', 'ack', 'find', 'fd'])
const READ_TOOLS = new Set(['Read', 'NotebookRead'])
const EDIT_TOOLS = new Set(['Edit', 'MultiEdit', 'Write', 'NotebookEdit'])

// What a tool call is to the effects: a jbcontext search, a local search, a read or an
// edit of a file, or none of these.
export function classifyCall(tool: string, args: unknown): CallRole | null {
  if (isJbcontextSearch(tool, args)) return 'search'
  if (tool === 'Grep' || tool === 'Glob') return 'local'
  if (READ_TOOLS.has(tool)) return 'read'
  if (EDIT_TOOLS.has(tool)) return 'edit'
  if (tool === 'WebFetch') return remoteRead(tool, args) !== null ? 'read' : null
  if (tool !== 'Bash') return null
  const command = (args as { command?: unknown } | null)?.command
  if (typeof command !== 'string') return null
  if (isGithubSearch(command)) return 'local'
  if (remoteRead(tool, args) !== null) return 'read'
  const first = commandSegments(command)[0]
  if (!first) return null
  const name = first[0]!.split('/').pop()!
  if (LOCAL_SEARCH_COMMANDS.has(name)) return 'local'
  if (name === 'git' && ['grep', 'ls-files'].includes(gitSub(first) ?? '')) return 'local'
  if (shellEdits(command).length > 0) return 'edit'
  if (shellRead(command) !== null) return 'read'
  return null
}

function gitSub(words: string[]): string | undefined {
  return words[1] === '-C' ? words[3] : words[1]
}

// ---------- shell words ----------

// A shell command's commands, split at `&&`, `||`, `;`, `|` and newlines, each as its
// words with quotes removed (unlike commandSegments, which blanks quoted strings).
export function shellWords(command: string): string[][] {
  const segments: string[][] = [[]]
  // A redirection to a descriptor (`2>&1`, `&>file`) stays one word: its `&` splits nothing.
  const token = /"((?:[^"\\]|\\.)*)"|'([^']*)'|(\|\||&&|[|;\n]|&(?!>))|((?:\d*>&\d*|&>|[^\s|;&"'])+)/g
  for (let match = token.exec(command); match; match = token.exec(command)) {
    if (match[3] !== undefined) {
      segments.push([])
      continue
    }
    // Inside double quotes a backslash escapes only `$`, a backtick, `"`, `\` and a newline.
    const text = match[1] !== undefined ? match[1].replace(/\\([$`"\\\n])/g, '$1') : (match[2] ?? match[4] ?? '')
    segments[segments.length - 1]!.push(text)
  }
  return segments.filter(words => words.length > 0 && words[0] !== 'cd' && !/^[A-Za-z_]\w*=/.test(words[0]!))
}

// The directory a command's leading `cd <dir> &&` moves to, when it names one.
export function leadingCd(command: string): string | null {
  const match = /^\s*cd\s+("([^"]+)"|'([^']+)'|(\S+))\s*(?:&&|;)/.exec(command)
  return match ? (match[2] ?? match[3] ?? match[4] ?? null) : null
}

// A shell command that prints part or all of one file: `sed -n 'A,Bp' file` or `cat file`.
export function shellRead(command: string): { path: string; start: number; end: number; isPartial: boolean } | null {
  const segment = shellWords(command)[0]
  if (!segment) return null
  const name = segment[0]!.split('/').pop()!
  const files = segment.slice(1).filter(word => !word.startsWith('-'))
  if (name === 'sed' && segment.includes('-n')) {
    const range = files.map(word => /^(\d+)(?:,(\d+))?p$/.exec(word)).find(Boolean)
    const path = files.filter(word => !/^\d+(?:,\d+)?p$/.test(word))
    if (!range || path.length !== 1) return null
    const start = Number(range[1])
    return { path: path[0]!, start, end: Number(range[2] ?? range[1]), isPartial: true }
  }
  if (name === 'cat' && files.length === 1) return { path: files[0]!, start: 1, end: Number.MAX_SAFE_INTEGER, isPartial: false }
  return null
}

// ---------- GitHub ----------

// A GitHub search: `gh search code|repos`, or `gh api search/...`.
export function isGithubSearch(command: string): boolean {
  return shellWords(command).some(words => {
    if (words[0]!.split('/').pop() !== 'gh') return false
    if (words[1] === 'search') return ['code', 'repos'].includes(words[2] ?? '')
    return words[1] === 'api' && words.slice(2).some(word => /^\/?search\//.test(word))
  })
}

// The flags of `gh search code|repos` that take a value, which is no query word.
const GH_VALUE_FLAGS = new Set([
  '--extension', '--filename', '--jq', '-q', '--json', '--language', '--limit', '-L', '--match', '--size', '--template', '-t',
  '--sort', '--order', '--topic', '--visibility', '--stars', '--forks', '--created', '--updated', '--license', '--followers',
  '--good-first-issues', '--help-wanted-issues', '--number-topics', '--include-forks',
])

// What a GitHub search looked for, and where: its repositories (`owner/name`) and owners
// from `--repo`/`-R`, `--owner` and the `repo:`, `org:`, `user:` qualifiers; scope null
// when it named none, a search of all of GitHub.
export function githubSearchOf(command: string): GithubSearch | null {
  for (const words of shellWords(command)) {
    if (words[0]!.split('/').pop() !== 'gh') continue
    if (words[1] === 'search' && ['code', 'repos'].includes(words[2] ?? '')) return githubTerms(words.slice(3), true)
    if (words[1] !== 'api') continue
    const args = words.slice(2)
    const endpoint = args.find(word => /^\/?search\//.test(word))
    if (endpoint === undefined) continue
    const fromUrl = /[?&]q=([^&]*)/.exec(endpoint)?.[1]
    // `-f q='…'` comes as the words `q=` and its quoted value.
    const fromField = args
      .map((word, at) => (/^(?:-[fF]|--field|--raw-field)$/.test(word) ? (args[at + 1] === 'q=' ? `q=${args[at + 2] ?? ''}` : args[at + 1]) : undefined))
      .find(value => value?.startsWith('q='))
    const query = fromUrl !== undefined ? decode(fromUrl.replace(/\+/g, ' ')) : (fromField?.slice(2) ?? '')
    return githubTerms(query.split(/\s+/), false)
  }
  return null
}

function githubTerms(terms: string[], hasFlags: boolean): GithubSearch {
  const repos: string[] = []
  const owners: string[] = []
  const words: string[] = []
  for (let at = 0; at < terms.length; at++) {
    const term = terms[at]!
    if (term === '') continue
    if (hasFlags && term.startsWith('-')) {
      const [flag, inline] = term.split(/=(.*)/s) as [string, string | undefined]
      const value = inline ?? (flag === '--repo' || flag === '-R' || flag === '--owner' || GH_VALUE_FLAGS.has(flag) ? terms[++at] : undefined)
      if (value === undefined) continue
      if (flag === '--repo' || flag === '-R') repos.push(...value.split(','))
      else if (flag === '--owner') owners.push(...value.split(','))
      continue
    }
    // A redirection (`2>/dev/null`) is no query word.
    if (hasFlags && /^\d*[<>]/.test(term)) continue
    const qualifier = /^(repo|org|user|[a-z-]+):(.+)$/i.exec(term)
    if (qualifier) {
      const kind = qualifier[1]!.toLowerCase()
      if (kind === 'repo') repos.push(qualifier[2]!)
      else if (kind === 'org' || kind === 'user') owners.push(qualifier[2]!)
      continue
    }
    words.push(term)
  }
  const clean = (list: string[]) => [...new Set(list.map(one => one.trim().toLowerCase().replace(/\.git$/, '')).filter(Boolean))]
  const scope = repos.length > 0 || owners.length > 0 ? { repos: clean(repos), owners: clean(owners) } : null
  return { query: words.join(' '), scope }
}

// Whether a GitHub search's scope covers a repository (its repositoryId, `host/owner/name`).
export function githubCovers(scope: GithubScope, key: string | null | undefined): boolean {
  if (scope === null) return true
  if (!key) return false
  const [owner, name] = key.toLowerCase().split('/').slice(-2)
  return scope.repos.includes(`${owner}/${name}`) || scope.owners.includes(owner!)
}

export type RemoteRead = { key: string; path: string; start: number; end: number; isPartial: boolean }

const WHOLE = Number.MAX_SAFE_INTEGER

function githubKey(owner: string, repo: string): string {
  return `github.com/${owner}/${repo.replace(/\.git$/, '')}`.toLowerCase()
}

function decode(path: string): string {
  try {
    return decodeURIComponent(path)
  } catch {
    return path
  }
}

// A file of a GitHub repository read without a checkout: `gh api repos/o/r/contents/<path>`
// (its lines when piped through `sed -n 'A,Bp'` or `head -n N`), or a WebFetch of its
// `github.com/o/r/blob/<ref>/<path>` (`#L5-L9` its lines) or `raw.githubusercontent.com` URL.
export function remoteRead(tool: string, args: unknown): RemoteRead | null {
  const record = (args ?? {}) as Record<string, unknown>
  if (tool === 'WebFetch') {
    const url = typeof record.url === 'string' ? record.url : ''
    const blob = /^https?:\/\/github\.com\/([^/]+)\/([^/]+)\/blob\/[^/]+\/([^?#]+)(?:\?[^#]*)?(?:#L(\d+)(?:-L(\d+))?)?$/.exec(url)
    if (blob) {
      const start = blob[4] ? Number(blob[4]) : 1
      return { key: githubKey(blob[1]!, blob[2]!), path: decode(blob[3]!), start, end: blob[4] ? Number(blob[5] ?? blob[4]) : WHOLE, isPartial: Boolean(blob[4]) }
    }
    const raw = /^https?:\/\/raw\.githubusercontent\.com\/([^/]+)\/([^/]+)\/[^/]+\/([^?#]+)/.exec(url)
    return raw ? { key: githubKey(raw[1]!, raw[2]!), path: decode(raw[3]!), start: 1, end: WHOLE, isPartial: false } : null
  }
  if (tool !== 'Bash' || typeof record.command !== 'string') return null
  const segments = shellWords(record.command)
  const at = segments.findIndex(words => words[0]!.split('/').pop() === 'gh' && words[1] === 'api')
  if (at < 0) return null
  const target = segments[at]!.slice(2).map(word => /^\/?repos\/([^/]+)\/([^/]+)\/contents\/([^?]+)/.exec(word)).find(Boolean)
  if (!target) return null
  let start = 1
  let end = WHOLE
  for (const words of segments.slice(at + 1)) {
    const name = words[0]!.split('/').pop()
    const range = name === 'sed' && words.includes('-n') ? words.map(word => /^(\d+)(?:,(\d+))?p$/.exec(word)).find(Boolean) : null
    if (range) {
      start = Number(range[1])
      end = Number(range[2] ?? range[1])
    }
    const head = name === 'head' ? words.map((word, i) => (word === '-n' ? words[i + 1] : /^-(\d+)$/.exec(word)?.[1])).find(Boolean) : null
    if (head && /^\d+$/.test(head)) end = Math.min(end, start + Number(head) - 1)
  }
  return { key: githubKey(target[1]!, target[2]!), path: decode(target[3]!), start, end, isPartial: end !== WHOLE }
}

// The files a shell command edits in place (`sed -i`, `perl -i`/`-pi`), each with the line
// its script names (`$. == 19`, sed's `19i\`, `5,9s/…/`) when it names one.
export function shellEdits(command: string): { path: string; line: number | null }[] {
  const out: { path: string; line: number | null }[] = []
  for (const segment of shellWords(command)) {
    const name = segment[0]!.split('/').pop()!
    const args = segment.slice(1)
    if (name === 'sed' && args.some(word => /^-[a-zA-Z]*i/.test(word) || word.startsWith('--in-place'))) {
      const scripts: string[] = []
      const files: string[] = []
      for (let at = 0; at < args.length; at++) {
        const word = args[at]!
        if (word === '-e' || word === '--expression') scripts.push(args[++at] ?? '')
        // BSD's `sed -i ''`: the empty backup suffix.
        else if (word.startsWith('-') || word === '') continue
        else if (scripts.length === 0 && !args.includes('-e')) scripts.push(word)
        else files.push(word)
      }
      const line = scripts.map(script => /^\s*(\d+)(?:,\d+)?\s*[aicsd]/.exec(script)).find(Boolean)
      for (const path of files) out.push({ path, line: line ? Number(line[1]) : null })
    } else if (name === 'perl' && args.some(word => /^-[a-zA-Z]*i/.test(word))) {
      let script = ''
      const files: string[] = []
      for (let at = 0; at < args.length; at++) {
        const word = args[at]!
        if (word.startsWith('-')) {
          if (/^-[a-zA-Z]*e$/.test(word)) script = args[++at] ?? ''
          continue
        }
        files.push(word)
      }
      const line = /\$\.\s*==\s*(\d+)/.exec(script)
      for (const path of files) out.push({ path, line: line ? Number(line[1]) : null })
    }
  }
  return out
}

// ---------- jbcontext search output ----------

export type ParsedHit = {
  path: string
  // The repository label printed before `File:`, or null when none was.
  label: string | null
  start: number | null
  lines: number
  isTruncated: boolean
  snippet: string[]
  // The workspace repository the hit lies in, once the workspace has placed it.
  inRepo?: string | null
  // The repositoryId of a remote hit (`jbcontext search --git-remote-url`).
  remote?: string | null
  // The repositoryId of the repository it lies in, when the workspace knows it.
  key?: string | null
}

const NO_RESULTS = /^(?:No relevant results found|No results found)/m
const HIT_HEADER = /^\s*\d+\.\s+(?:(.+?):\s+)?File:\s+(.+?)\s*$/
const NUMBERED_LINE = /^\s*(\d+)\|\s?(.*)$/
const TRUNCATED = /\.\.\.\s*$/

// The hits of a jbcontext search, as its CLI or MCP output printed them (the hybrid
// text, or the CLI's `--json-output` line); null when the text is no search output.
export function parseSearchOutput(text: string): { hits: ParsedHit[] } | null {
  const json = parseSearchJson(text)
  if (json !== null) return json

  const hits: ParsedHit[] = []
  let current: ParsedHit | null = null
  for (const line of text.split('\n')) {
    const header = HIT_HEADER.exec(line)
    if (header) {
      current = { path: header[2]!, label: header[1] ?? null, start: null, lines: 0, isTruncated: false, snippet: [] }
      hits.push(current)
      continue
    }
    const numbered = current ? NUMBERED_LINE.exec(line) : null
    if (current && numbered) {
      if (current.start === null) current.start = Number(numbered[1])
      current.lines++
      current.snippet.push(numbered[2] ?? '')
      continue
    }
    if (line.trim() === '---') current = null
  }
  for (const hit of hits) {
    const last = hit.snippet.length - 1
    if (last >= 0 && TRUNCATED.test(hit.snippet[last]!)) {
      hit.isTruncated = true
      hit.snippet[last] = hit.snippet[last]!.replace(TRUNCATED, '')
    }
  }
  if (hits.length > 0) return { hits }
  return NO_RESULTS.test(text) ? { hits: [] } : null
}

function parseSearchJson(text: string): { hits: ParsedHit[] } | null {
  const lines = text.split('\n').filter(line => line.trimStart().startsWith('{"type":"search_result"'))
  if (lines.length === 0) return null
  const hits: ParsedHit[] = []
  for (const line of lines) {
    let parsed
    try {
      parsed = JSON.parse(line)
    } catch {
      continue
    }
    for (const one of Array.isArray(parsed?.results) ? parsed.results : []) {
      const path = one?.result?.sourcePosition?.relativePath
      if (typeof path !== 'string') continue
      const content = typeof one.content === 'string' ? one.content.split('\n') : []
      hits.push({
        path,
        label: typeof parsed.repository === 'string' ? parsed.repository : null,
        start: typeof one.contentStartLine === 'number' ? one.contentStartLine : null,
        lines: content.length,
        isTruncated: false,
        snippet: content,
      })
    }
  }
  return { hits }
}

// Whether a hit's repository label names the session's repository.
export function isThisRepo(label: string | null, repoKey: string | null): boolean {
  if (label === null) return true
  if (repoKey === null) return false
  const normalized = normalizeRepo(label)
  return normalized === repoKey || normalized === repoName(repoKey).toLowerCase()
}

const MAX_SNIPPET_LINES = 40

// The hits grouped by file, their ranges merged.
export function groupHits(hits: ParsedHit[], repoKey: string | null): Omit<HitFile, 'isKnown' | 'isFirstFinder'>[] {
  const files = new Map<string, Omit<HitFile, 'isKnown' | 'isFirstFinder'>>()
  for (const [at, hit] of hits.entries()) {
    const repo = isThisRepo(hit.label, repoKey) ? null : hit.label
    const path = stripDot(hit.path)
    const key = `${repo ?? ''}|${path}`
    const file = files.get(key) ?? {
      path,
      repo,
      ranges: [],
      snippet: [],
      use: null,
      rank: at + 1,
      inRepo: hit.inRepo ?? null,
      remote: repo !== null ? (hit.remote ?? null) : null,
      key: hit.key ?? (repo === null ? repoKey : (hit.remote ?? null)),
    }
    if (hit.start !== null && hit.lines > 0) {
      file.ranges.push({ start: hit.start, end: hit.start + hit.lines - 1, isTruncated: hit.isTruncated })
    }
    for (const line of hit.snippet) {
      const trimmed = line.trim()
      if (trimmed.length >= 8 && file.snippet.length < MAX_SNIPPET_LINES) file.snippet.push(trimmed)
    }
    files.set(key, file)
  }
  return [...files.values()].map(file => ({
    ...file,
    defines: definitions(file.snippet),
  }))
}

// ---------- identifiers ----------

const MAX_DEFINES = 10
const MAX_EDIT_WORDS = 200
const CODE_WORDS = new Set([
  'abstract', 'async', 'await', 'boolean', 'break', 'case', 'catch', 'class', 'const', 'continue', 'data', 'default',
  'def', 'elif', 'else', 'enum', 'error', 'export', 'extends', 'false', 'final', 'finally', 'from', 'func', 'function',
  'implements', 'import', 'index', 'init', 'interface', 'item', 'items', 'key', 'keys', 'lambda', 'length', 'list',
  'main', 'map', 'name', 'none', 'null', 'number', 'object', 'override', 'package', 'print', 'println', 'private',
  'protected', 'public', 'result', 'return', 'self', 'setup', 'static', 'string', 'struct', 'super', 'switch', 'test',
  'this', 'throw', 'throws', 'true', 'type', 'typeof', 'undefined', 'value', 'values', 'void', 'when', 'while', 'with',
  'yield', 'tostring', 'hashcode', 'equals', 'val', 'var', 'let', 'fun', 'new', 'and', 'not', 'for', 'try',
])

// The identifiers in code: three characters or more, keywords and the commonest names left out.
export function identifiers(text: string): Set<string> {
  const out = new Set<string>()
  for (const match of text.matchAll(/[A-Za-z_][A-Za-z0-9_]{2,}/g)) {
    if (!CODE_WORDS.has(match[0].toLowerCase())) out.add(match[0])
  }
  return out
}

// A name unlikely to turn up by chance: camelCase, PascalCase with two humps, or snake_case.
export function isDistinctive(name: string): boolean {
  return name.length >= 4 && (/[a-z0-9][A-Z]/.test(name) || /[A-Za-z0-9]_[A-Za-z]/.test(name))
}

const DEFINITION = [
  /\b(?:class|interface|object|enum|struct|trait|record|protocol|typealias|type|fun|def|function|message|service|module)\s+([A-Za-z_][A-Za-z0-9_]*)/g,
  /\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]*)/g,
]
// A value declaration that opens its line; it defines something only as a constant (below).
const VALUE_DEFINITION =
  /^\s*(?:(?:export|private|internal|public|protected|static|final|override|const|readonly|lateinit)\s+)*(?:const|let|var|val)\s+([A-Za-z_][A-Za-z0-9_]*)\s*[=:]/g

// The names a snippet defines, those distinctive enough to mean that one thing.
export function definitions(lines: string[]): string[] {
  const out = new Set<string>()
  for (const line of lines) {
    const names = DEFINITION.flatMap(pattern => [...line.matchAll(pattern)].map(match => match[1]!))
    // A property or a local variable is not what the code elsewhere names: only a
    // constant (`const val`, `export const`, UPPER_SNAKE) counts.
    for (const match of line.matchAll(VALUE_DEFINITION)) {
      const name = match[1]!
      if (/\bconst\s+val\b|\bexport\b/.test(line) || /^[A-Z][A-Z0-9]*_[A-Z0-9_]+$/.test(name)) names.push(name)
    }
    for (const name of names) {
      if (CODE_WORDS.has(name.toLowerCase())) continue
      if (isDistinctive(name) || (/^[A-Z]/.test(name) && name.length >= 5)) out.add(name)
    }
  }
  return [...out].slice(0, MAX_DEFINES)
}

// Code with its comments taken out: `//` and `#` to the line's end, `/* */` blocks, and
// lines a block comment continues (`* ...`).
export function withoutComments(text: string): string {
  return text
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .split('\n')
    .map(line => (/^\s*\*/.test(line) ? '' : line.replace(/(^|\s)(?:\/\/|#).*$/, '$1')))
    .join('\n')
}

// The identifiers an edit brings into a file's code: in its new text, outside comments,
// and not in the file before.
export function introducedWords(newText: string, oldText: string): string[] {
  const old = identifiers(oldText)
  return [...identifiers(withoutComments(newText))].filter(word => !old.has(word)).slice(0, MAX_EDIT_WORDS)
}

// ---------- local searches ----------

export type LocalOutcome = { outcome: 'empty' | 'found' | 'failed'; paths: string[]; patterns: string[] }

const MAX_LOCAL_PATHS = 500
const FAILURE = /regex parse error|No such file or directory|Invalid (?:regular expression|argument)|unrecognized option|unknown option/i
// gh's own errors, as it prints them on a line of their own: an HTTP status, a sign-in or network failure.
const GH_FAILURE = /^(?:HTTP \d{3}\b|.*\bgh auth login\b|error connecting to )/im

// How a local search went, from its output: empty, found something (and which files it
// named), or failed (an error, which says nothing about the code).
export function parseLocalOutcome(tool: string, args: unknown, text: string, isError: boolean): LocalOutcome {
  const record = (args ?? {}) as Record<string, unknown>
  const patterns = localPatterns(tool, record)
  const command = typeof record.command === 'string' ? record.command : ''
  const segments = shellWords(command)
  // gh exits 0 when nothing matched, so any other exit is an error; grep and rg exit 1 for no match.
  const isGh = segments[0]?.[0]?.split('/').pop() === 'gh'
  const exit = /^\s*Exit code (\d+)/m.exec(text)
  const tail = withoutTrailingEcho(
    segments,
    text
      .replace(/^\s*Exit code \d+\s*$/m, '')
      // The placeholder the model reads for a command that printed nothing.
      .replace(/^\s*\([^()\n]*\bno (?:output|content)\)\s*$/im, ''),
  )
  const body = tail.body
  const code = tail.status ?? (exit ? Number(exit[1]) : isError ? 1 : 0)

  if (code >= (isGh ? 1 : 2) || (isGh && GH_FAILURE.test(body)) || (FAILURE.test(body) && !/^\S+:\d+:/m.test(body))) {
    return { outcome: 'failed', paths: [], patterns }
  }
  if (/^No (?:files|matches) found/i.test(body) || body === '') return { outcome: 'empty', paths: [], patterns }
  // GitHub's: `gh search` on a terminal, with `--json`, or `gh api search/...`.
  if (/^no \w+ (?:results )?matched your search/i.test(body) || body === '[]' || /"total_count"\s*:\s*0\b/.test(body)) {
    return { outcome: 'empty', paths: [], patterns }
  }
  if (/\|\s*wc\s+-l\s*$/.test(command) && body === '0') return { outcome: 'empty', paths: [], patterns }

  const paths: string[] = []
  for (const line of body.split('\n')) {
    if (paths.length >= MAX_LOCAL_PATHS) break
    const trimmed = line.trim()
    const withLine = /^(\S+?):\d+(?:[:-]|$)/.exec(trimmed)
    // `path:text`, as rg and grep -r print a match without -n (rg's default off a terminal).
    const withText = withLine ? null : /^([^\s:]+):/.exec(trimmed)
    if (withLine) paths.push(withLine[1]!)
    else if (withText && isFileLike(withText[1]!)) paths.push(withText[1]!)
    else if (/^[^\s:]+$/.test(trimmed) && isFileLike(trimmed)) paths.push(trimmed)
  }
  return { outcome: 'found', paths: [...new Set(paths)], patterns }
}

// A search's output without what its trailing `echo`/`printf` steps printed (`; echo
// "exit=$?"`, `; echo ---`), which reports on the search and is none of its results. Those
// steps print the last lines, so they are matched from the end, each once, up to the first
// line that differs. A `$?` printed by the step right after the search is its exit code.
function withoutTrailingEcho(segments: string[][], output: string): { body: string; status: number | null } {
  let first = segments.length
  while (first > 1 && isEchoStep(segments[first - 1]!)) first--
  const lines = output.trimEnd().split('\n')
  let end = lines.length
  let status: number | null = null
  // Only `search; echo …` reports the search's `$?`: after a pipe it is the pipe's last command's.
  const expected = segments.slice(first).flatMap((words, at) => echoedLines(words).map(line => ({ line, isSearchStatus: at === 0 && first === 1 })))
  for (const { line, isSearchStatus } of expected.reverse()) {
    while (end > 0 && lines[end - 1]!.trim() === '') end--
    const match = line && end > 0 ? line.exec(lines[end - 1]!.trim()) : null
    if (!match) break
    if (isSearchStatus && match.groups?.status !== undefined) status = Number(match.groups.status)
    end--
  }
  return { body: lines.slice(0, end).join('\n').trim(), status }
}

function isEchoStep(words: string[]): boolean {
  const name = words[0]!.split('/').pop()
  return name === 'echo' || (name === 'printf' && words[1] !== undefined)
}

// The lines one `echo`/`printf` step prints, each as a pattern; null for a line that could
// be anything (`echo $x`). Blank lines are left out: blank output lines are skipped anyway.
function echoedLines(words: string[]): (RegExp | null)[] {
  if (words[0]!.split('/').pop() === 'printf') {
    const values = words.slice(2)
    let conversion = 0
    return words[1]!.split(/\\n|\n/).flatMap(line => {
      const parts = line.split(/(%%|%[-+ #0-9.]*[a-zA-Z]|\$\([^)]*\)|\$\{[^}]*\}|\$[?#@*$!\w]+)/)
      const pattern = linePattern(parts.map((part, at) => {
        if (at % 2 === 0 || part === '%%') return { text: part === '%%' ? '%' : part }
        if (!part.startsWith('%')) return { any: true }
        return values[conversion++] === '$?' ? { status: true } : { any: true }
      }))
      return pattern === undefined ? [] : [pattern]
    })
  }
  const args = words.slice(1)
  let interprets = false
  while (args.length > 0 && /^-[neE]+$/.test(args[0]!)) interprets ||= args.shift()!.includes('e')
  return args
    .join(' ')
    .split(interprets ? /\\n|\n/ : '\n')
    .flatMap(line => {
      const parts = line.split(/(\$\([^)]*\)|\$\{[^}]*\}|\$[?#@*$!\w]+)/)
      const pattern = linePattern(parts.map((part, at) => (at % 2 === 0 ? { text: part } : part === '$?' ? { status: true } : { any: true })))
      return pattern === undefined ? [] : [pattern]
    })
}

// A printed line's pattern from its pieces: literal text, a value that could be anything, or
// the exit code `$?` (a number, the first one captured as `status`). Spaces may be dropped,
// as an empty value leaves them at the line's ends. Undefined for a blank line.
function linePattern(pieces: ({ text: string } | { any: true } | { status: true })[]): RegExp | null | undefined {
  const literal = pieces.map(piece => ('text' in piece ? piece.text : '')).join('').trim()
  if (pieces.every(piece => 'text' in piece) && literal === '') return undefined
  if (literal === '' && !pieces.some(piece => 'status' in piece)) return null
  let hasStatus = false
  const source = pieces
    .map(piece => {
      if ('text' in piece) return piece.text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\s+/g, '\\s*')
      if ('any' in piece) return '.*'
      if (hasStatus) return '\\d+'
      hasStatus = true
      return '(?<status>\\d+)'
    })
    .join('')
  return new RegExp(`^\\s*${source}\\s*$`)
}

// A word that names a file: a path or a name with an extension.
function isFileLike(word: string): boolean {
  return word.includes('/') || /\.\w{1,8}$/.test(word)
}

const VALUE_FLAGS = new Set(['-A', '-B', '-C', '-m', '-g', '-t', '-T', '--glob', '--type', '--max-count', '-f', '--include', '--exclude', '--context', '-d', '--max-depth'])

function localPatterns(tool: string, record: Record<string, unknown>): string[] {
  if (tool === 'Grep' || tool === 'Glob') return typeof record.pattern === 'string' ? [record.pattern] : []
  const command = typeof record.command === 'string' ? record.command : ''
  const segment = shellWords(command)[0]
  if (!segment) return []
  const name = segment[0]!.split('/').pop()!
  const words = name === 'git' ? segment.slice(segment[1] === '-C' ? 4 : 2) : segment.slice(1)
  if (name === 'find') {
    return words.flatMap((word, at) => (['-name', '-iname', '-path', '-regex'].includes(word) && words[at + 1] ? [words[at + 1]!] : []))
  }
  const explicit = words.flatMap((word, at) => (word === '-e' && words[at + 1] ? [words[at + 1]!] : []))
  if (explicit.length > 0) return explicit
  for (let at = 0; at < words.length; at++) {
    const word = words[at]!
    if (VALUE_FLAGS.has(word)) {
      at++
      continue
    }
    if (!word.startsWith('-')) return [word]
  }
  return []
}

// ---------- paths ----------

function stripDot(path: string): string {
  return path.replace(/^\.\//, '')
}

// A path as the repository names it: relative paths kept (they name the repository's
// files), absolute ones under the root, a worktree's under `.claude/worktrees/<name>/`
// included, made relative; null for a path outside the repository.
export function toRepoPath(path: string, root: string): string | null {
  if (!path.startsWith('/')) return stripDot(path)
  const base = root.replace(/\/+$/, '')
  if (base === '' || !path.startsWith(`${base}/`)) return null
  const relative = path.slice(base.length + 1)
  const worktree = /^\.claude\/worktrees\/[^/]+\/(.+)$/.exec(relative)
  return worktree ? worktree[1]! : relative
}

// Whether a local search's mention names this file: the same path, or one is the
// other's tail (a search run from a subdirectory names its files relative to it).
export function isMentioned(seen: readonly string[], path: string): boolean {
  return seen.some(one => one === path || one.endsWith(`/${path}`) || path.endsWith(`/${one}`))
}

// `a/b/../c` as `a/c`, `./` and doubled slashes dropped.
export function normalizePath(path: string): string {
  const out: string[] = []
  for (const part of path.split('/')) {
    if (part === '.' || (part === '' && out.length > 0)) continue
    if (part === '..' && out.length > 0 && out[out.length - 1] !== '..' && out[out.length - 1] !== '') out.pop()
    else out.push(part)
  }
  return out.join('/') || '/'
}

// A path as the shell expands it: a leading `~`, `$HOME` or `${HOME}` made the home directory.
// The mod reads commands as written, before the shell expands them.
export function expandHome(path: string, home: string | null): string {
  if (!home) return path
  return path.replace(/^(?:~|\$HOME|\$\{HOME\})(?=\/|$)/, () => home.replace(/\/+$/, '') || '/')
}

// Whether a path still holds an expansion the mod can't follow: `~user`, another variable,
// `$(...)` or a backtick. Where such a path points is unknown.
export function hasExpansion(path: string): boolean {
  return /(?:^|\/)~|[$`]/.test(path)
}

// The directory a shell command works in: its leading `cd`, against the shell's own
// directory when relative, else the shell's directory; null when neither is known.
export function commandDir(command: string | null, shellDir: string | null, home: string | null = null): string | null {
  const named = command ? leadingCd(command) : null
  if (named === null) return shellDir
  const cd = expandHome(named, home)
  if (cd.startsWith('/')) return normalizePath(cd)
  return shellDir ? normalizePath(`${shellDir}/${cd}`) : null
}

// A path a call named, made absolute against the directory it ran in when it is relative.
export function absolutePath(path: string, dir: string | null): string {
  return path.startsWith('/') || dir === null ? path : normalizePath(`${dir}/${stripDot(path)}`)
}

// A local search's paths as the repository names them, a leading `cd` and the shell's
// directory honoured.
export function localPathsInRepo(paths: string[], command: string | null, root: string, shellDir: string | null = null, home: string | null = null): string[] {
  const dir = commandDir(command, shellDir, home)
  return paths
    .map(path => absolutePath(path, dir))
    .map(path => toRepoPath(path, root))
    .filter((path): path is string => path !== null)
}

// ---------- words ----------

const STOPWORDS = new Set([
  // English
  'the', 'and', 'for', 'with', 'that', 'this', 'from', 'into', 'are', 'was', 'were', 'which', 'what', 'when', 'who',
  'its', 'all', 'any', 'can', 'does', 'not', 'but', 'has', 'have', 'our', 'their', 'there', 'then', 'than', 'out',
  'about', 'over', 'under', 'via', 'per', 'each', 'other', 'some', 'such', 'only',
  // query filler
  'where', 'how', 'why', 'find', 'finds', 'code', 'implement', 'implements', 'implementation', 'implemented', 'handle',
  'handles', 'handled', 'handling',
  'logic', 'use', 'used', 'using', 'function', 'method', 'class', 'file', 'files', 'place', 'part', 'way', 'done',
  'happen', 'happens', 'work', 'works', 'located', 'defined', 'definition', 'responsible',
  // language keywords
  'const', 'let', 'var', 'val', 'fun', 'def', 'return', 'import', 'export', 'public', 'private', 'protected', 'static',
  'void', 'new', 'true', 'false', 'null', 'undefined', 'string', 'int', 'boolean', 'number', 'async', 'await', 'else',
  'override', 'internal', 'object', 'interface', 'type', 'package',
])

function stem(word: string): string {
  if (word.length > 4 && word.endsWith('ies')) return `${word.slice(0, -3)}y`
  if (word.length > 5 && word.endsWith('ing')) return word.slice(0, -3)
  if (word.length > 4 && word.endsWith('ed')) return word.slice(0, -2)
  if (word.length > 4 && word.endsWith('es')) return word.slice(0, -2)
  if (word.length > 3 && word.endsWith('s') && !word.endsWith('ss')) return word.slice(0, -1)
  return word
}

// The meaningful words of a text, identifiers split (`HTTPServerConfig` is http, server,
// config; `stats_writer` is stats, writer), lowercased, stemmed, stopwords and words
// under 3 letters dropped.
export function tokens(text: string): Set<string> {
  const out = new Set<string>()
  for (const word of text.split(/[^A-Za-z0-9]+/)) {
    const parts = word
      .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
      .replace(/([A-Z]+)([A-Z][a-z])/g, '$1 $2')
      .replace(/([A-Za-z])(\d)/g, '$1 $2')
      .replace(/(\d)([A-Za-z])/g, '$1 $2')
      .split(' ')
    for (const part of parts) {
      const lower = part.toLowerCase()
      if (lower.length < 3 || /^\d+$/.test(lower) || STOPWORDS.has(lower)) continue
      out.add(stem(lower))
    }
  }
  return out
}

// Two stems name the same thing: equal, or the shorter (4 letters or more) begins the
// longer (`write` and `writer`).
export function tokenMatch(a: string, b: string): boolean {
  if (a === b) return true
  const [shorter, longer] = a.length <= b.length ? [a, b] : [b, a]
  return shorter.length >= 4 && longer.startsWith(shorter)
}

function sharesWord(a: Set<string>, b: Set<string>): boolean {
  for (const one of a) for (const other of b) if (tokenMatch(one, other)) return true
  return false
}

// ---------- the ledger ----------

export const EMPTY_WINDOW: LoopWindow = { empty: 0, nonEmpty: 0, patterns: [], steps: [] }
export const EMPTY_LEDGER: JbLedger = { turn: 0, seq: 0, seen: [], windows: {}, searches: [], touched: [], firstEdit: null }

const MAX_SEEN = 5_000
const MAX_SEARCHES = 50
const MAX_PATTERNS = 20
const MAX_GITHUB = 20
// What a trail keeps: the local searches before a search, and the uses after it.
const MAX_TRAIL_LOCALS = 6
const MAX_TRAIL_USES = 8
const MAX_SAMPLE = 3

// Lines a read or an edit may be off a hit's range and still be at it; and the most a
// read may span to count as aimed (a whole-file read is aimed at nothing).
const NEAR = 10
const TRUNCATED_SLACK = 20
const MAX_AIMED_READ = 300

export type UseDetail =
  | { kind: 'read'; start: number; end: number; isPartial: boolean }
  | { kind: 'edit'; hunks: { start: number; end: number }[]; oldLines: string[] }

export type LedgerEvent =
  | { type: 'turn' }
  | {
      type: 'search'
      id: string
      loop: string
      doneSeq: number
      query: string
      hits: ParsedHit[]
      repoKey: string | null
      // The workspace repository the session runs in; null in an umbrella above them all.
      cwdRepo?: string | null
    }
  | {
      type: 'local'
      loop: string
      seq: number
      outcome: LocalOutcome['outcome']
      paths: string[]
      patterns: string[]
      id?: string | null
      label?: string
      source?: 'github'
      // A GitHub search's query and scope.
      github?: GithubSearch
    }
  | {
      type: 'use'
      path: string
      startSeq: number
      doneSeq: number
      detail: UseDetail
      id?: string | null
      tool?: string
      // The workspace repository of the path, and for an edit the identifiers it brought in.
      repo?: string | null
      words?: string[]
      // A remote repository's file (repositoryId) read without a checkout.
      remote?: string
      // The lines a read through GitHub printed: a `--git-remote-url` hit comes without a
      // snippet, so its definitions are taken from what Claude read of it.
      lines?: string[]
    }

// The ledger after one event, and the ids of the searches whose effects may have changed.
export function reduce(ledger: JbLedger, event: LedgerEvent): { ledger: JbLedger; changed: string[] } {
  switch (event.type) {
    case 'turn': {
      const turn = ledger.turn + 1
      return {
        ledger: {
          ...ledger,
          turn,
          seen: [],
          windows: {},
          searches: ledger.searches.filter(one => one.turn >= turn - 1),
          touched: [],
          firstEdit: null,
        },
        changed: [],
      }
    }
    case 'search': {
      const window = ledger.windows[event.loop] ?? EMPTY_WINDOW
      const earlier = ledger.searches.filter(one => one.turn === ledger.turn)
      const files: HitFile[] = groupHits(event.hits, event.repoKey).map(file => ({
        ...file,
        isKnown: file.repo === null && isMentioned(ledger.seen, file.path),
        isFirstFinder: !earlier.some(one => one.files.some(other => other.repo === file.repo && other.path === file.path)),
      }))
      const record: SearchRecord = {
        id: event.id,
        turn: ledger.turn,
        loop: event.loop,
        doneSeq: event.doneSeq,
        query: event.query,
        files,
        window,
        hitCount: event.hits.length,
        uses: [],
        home: event.cwdRepo ? [event.cwdRepo] : [...(ledger.touched ?? [])],
      }
      // A search that found nothing leaves the loop's empty greps to the next one.
      const windows = files.length > 0 ? { ...ledger.windows, [event.loop]: EMPTY_WINDOW } : ledger.windows
      return {
        ledger: {
          ...ledger,
          seq: Math.max(ledger.seq, event.doneSeq),
          windows,
          searches: [...ledger.searches, record].slice(-MAX_SEARCHES),
        },
        changed: [],
      }
    }
    case 'local': {
      if (event.outcome === 'failed') return { ledger: { ...ledger, seq: Math.max(ledger.seq, event.seq) }, changed: [] }
      const window = ledger.windows[event.loop] ?? EMPTY_WINDOW
      const step: TrailLocal = {
        id: event.id ?? null,
        label: event.label ?? event.patterns.join(' '),
        outcome: event.outcome,
        files: event.paths.length,
        sample: event.paths.slice(0, MAX_SAMPLE),
        ...(event.source ? { source: event.source } : {}),
      }
      // A GitHub search counts apart: it is no grep of this checkout.
      const next: LoopWindow = event.source === 'github' ? {
        ...window,
        github: [...(window.github ?? []), { ...(event.github ?? { query: '', scope: null }), outcome: event.outcome }].slice(-MAX_GITHUB),
        steps: [...(window.steps ?? []), step].slice(-MAX_TRAIL_LOCALS),
      } : {
        empty: window.empty + (event.outcome === 'empty' ? 1 : 0),
        nonEmpty: window.nonEmpty + (event.outcome === 'found' ? 1 : 0),
        patterns: [...window.patterns, ...event.patterns].slice(-MAX_PATTERNS),
        steps: [...(window.steps ?? []), step].slice(-MAX_TRAIL_LOCALS),
        ...(window.github ? { github: window.github } : {}),
      }
      return {
        ledger: {
          ...ledger,
          seq: Math.max(ledger.seq, event.seq),
          seen: addSeen(ledger.seen, event.paths),
          windows: { ...ledger.windows, [event.loop]: next },
        },
        changed: [],
      }
    }
    case 'use': {
      const changed: string[] = []
      const repo = event.repo ?? null
      const isEdit = event.detail.kind === 'edit'
      const firstEdit = ledger.firstEdit ?? (isEdit ? repo : null)
      const isFirstEdit = firstEdit !== null && (ledger.firstEdit ?? null) === null
      const searches = ledger.searches.map(search => {
        if (search.doneSeq >= event.startSeq) return search
        let isChanged = false
        const steps: TrailUse[] = []
        const files = search.files.map(file => {
          let next = file
          const isFile = event.remote
            ? file.remote === event.remote && file.path === event.path
            : file.repo === null && file.path === event.path
          if (isFile) {
            steps.push(trailUse(event, file))
            const use = mergeUse(file.use, event.detail, file)
            if (!sameUse(use, file.use)) next = { ...next, use }
            const read = event.lines ? definitions(event.lines.map(line => line.trim())) : []
            const fresh = read.filter(name => !(file.defines ?? []).includes(name))
            if (fresh.length > 0) next = { ...next, defines: [...(file.defines ?? []), ...fresh].slice(0, MAX_DEFINES * 3) }
          }
          const carried = isEdit ? carriedInto(next, repo, event) : null
          if (carried) next = { ...next, carried }
          if (next !== file) isChanged = true
          return next
        })
        // A use the badge already counts still goes on the trail; a search with no home
        // yet takes the turn's first edited repository as it.
        const isHomed = isFirstEdit && search.turn === ledger.turn && (search.home ?? []).length === 0
        if (steps.length === 0 && !isChanged && !isHomed) return search
        changed.push(search.id)
        const uses = steps.length > 0 ? [...(search.uses ?? []), ...steps].slice(-MAX_TRAIL_USES) : search.uses
        // The home is fixed here, so a later turn's first edit never moves it.
        const home = isHomed ? [firstEdit!] : search.home
        return { ...search, files: isChanged ? files : search.files, uses, home }
      })
      // Only the agent's own way into a repository makes it home: following a search's
      // hit into another one does not.
      const isHit = ledger.searches.some(
        search => search.turn === ledger.turn && search.doneSeq < event.startSeq && search.files.some(file => file.repo === null && file.path === event.path),
      )
      const touched = ledger.touched ?? []
      return {
        ledger: {
          ...ledger,
          seq: Math.max(ledger.seq, event.doneSeq),
          seen: event.remote ? ledger.seen : addSeen(ledger.seen, [event.path]),
          searches,
          touched: repo !== null && !isHit && !touched.includes(repo) ? [...touched, repo] : touched,
          firstEdit,
        },
        changed,
      }
    }
  }
}

// What an edit in another repository took from a hit: the names the hit defines that it
// brought in; null when none, or when already noted.
function carriedInto(
  file: HitFile,
  repo: string | null,
  event: Extract<LedgerEvent, { type: 'use' }>,
): HitFile['carried'] {
  const words = event.words ?? []
  if (words.length === 0 || repo === null) return null
  if (!file.remote && (!file.inRepo || file.inRepo === repo)) return null
  if (file.carried) return null
  const brought = new Set(words)
  const defined = (file.defines ?? []).filter(name => brought.has(name))
  return defined.length > 0 ? { level: 'defined', words: defined, into: event.path } : null
}

function addSeen(seen: string[], paths: string[]): string[] {
  const fresh = paths.filter(path => !seen.includes(path))
  return fresh.length === 0 ? seen : [...seen, ...fresh].slice(-MAX_SEEN)
}

function sameUse(a: HitUse | null, b: HitUse | null): boolean {
  return a?.read === b?.read && a?.edited === b?.edited && a?.exact === b?.exact
}

function mergeUse(use: HitUse | null, detail: UseDetail, file: HitFile): HitUse {
  const base = use ?? { read: false, edited: false, exact: false }
  return {
    read: base.read || detail.kind === 'read',
    edited: base.edited || detail.kind === 'edit',
    exact: base.exact || isAimed(detail, file),
  }
}

// A hit file's path as the trail shows it: a remote repository's prefixed by its name.
function shownPath(file: Pick<HitFile, 'path' | 'remote' | 'inRepo'>): string {
  return file.remote ? `${file.inRepo ?? file.remote}:${file.path}` : file.path
}

// A use as the trail shows it: what was read or changed, and the hit it fell on.
function trailUse(event: Extract<LedgerEvent, { type: 'use' }>, file: HitFile): TrailUse {
  const { detail } = event
  const lines =
    detail.kind === 'read'
      ? detail.isPartial && detail.end < Number.MAX_SAFE_INTEGER / 2
        ? { start: detail.start, end: detail.end }
        : null
      : (detail.hunks[0] ?? null)
  // The hit nearest what was used: the one it overlaps, else the first.
  const range =
    (lines && file.ranges.find(one => overlaps(lines, widened(one)))) ?? file.ranges[0] ?? null
  return {
    id: event.id ?? null,
    kind: detail.kind,
    tool: event.tool ?? (detail.kind === 'read' ? 'Read' : 'Edit'),
    path: shownPath(file),
    lines,
    rank: file.rank ?? 0,
    hit: range ? { start: range.start, end: range.end } : null,
    exact: isAimed(detail, file),
  }
}

function widened(range: HitRange): { start: number; end: number } {
  return { start: range.start - NEAR, end: range.end + NEAR + (range.isTruncated ? TRUNCATED_SLACK : 0) }
}

function overlaps(a: { start: number; end: number }, b: { start: number; end: number }): boolean {
  return a.start <= b.end && b.start <= a.end
}

// Whether a read or an edit landed on the lines the hit pointed at.
export function isAimed(detail: UseDetail, file: Pick<HitFile, 'ranges' | 'snippet'>): boolean {
  if (file.ranges.length === 0) return false
  if (detail.kind === 'read') {
    if (!detail.isPartial || detail.end - detail.start + 1 > MAX_AIMED_READ) return false
    return file.ranges.some(range => overlaps(detail, widened(range)))
  }
  if (detail.hunks.some(hunk => file.ranges.some(range => overlaps(hunk, widened(range))))) return true
  // The same code the hit showed, wherever it has moved to since.
  return detail.oldLines.some(line => {
    const trimmed = line.trim()
    return trimmed.length >= 8 && file.snippet.includes(trimmed)
  })
}

// ---------- effects ----------

export const NO_EFFECTS: SearchEffects = {
  afterEmpty: 0,
  byMeaning: false,
  exactLines: false,
  filesChanged: 0,
  usedFiles: 0,
  cross: null,
}

const CROSS_ORDER: CrossLevel[] = ['read', 'defined', 'changed']

export type CrossFile = { file: HitFile; repo: string; level: CrossLevel; words: string[]; into: string | null }

// The search's files in another repository of the workspace than the ones the agent
// worked in, each with the strongest way it helped; none while it has no home.
export function crossFiles(search: SearchRecord): CrossFile[] {
  const home = search.home ?? []
  const missed = identifiers(
    (search.window.steps ?? []).filter(step => step.outcome === 'empty').map(step => step.label).join(' '),
  )
  const out: CrossFile[] = []
  for (const file of search.files) {
    // A remote repository's file is always another repository's; a checkout's, once the
    // search has a home it is not in.
    if (!file.remote && (!file.inRepo || file.repo !== null || home.length === 0 || home.includes(file.inRepo))) continue
    const isUsed = file.use !== null || Boolean(file.carried)
    const grepped = isUsed ? (file.defines ?? []).filter(name => missed.has(name)) : []
    const hit = (level: CrossLevel, words: string[] = [], into: string | null = null) =>
      out.push({ file, repo: file.inRepo ?? file.remote!, level, words, into })
    if (file.use?.edited) hit('changed')
    else if (file.carried) hit('defined', file.carried.words, file.carried.into)
    else if (grepped.length > 0) hit('defined', grepped)
    else if (file.use?.read) hit('read')
  }
  return out
}

function strongestCross(files: CrossFile[]): SearchEffects['cross'] {
  let best: CrossLevel | null = null
  for (const one of files) if (best === null || CROSS_ORDER.indexOf(one.level) > CROSS_ORDER.indexOf(best)) best = one.level
  if (best === null) return null
  return { level: best, repos: [...new Set(files.filter(one => one.level === best).map(one => one.repo))] }
}

function mergeCross(a: SearchEffects['cross'], b: SearchEffects['cross']): SearchEffects['cross'] {
  if (!a) return b ?? null
  if (!b) return a
  const order = CROSS_ORDER.indexOf(a.level) - CROSS_ORDER.indexOf(b.level)
  if (order !== 0) return order > 0 ? a : b
  return { level: a.level, repos: [...new Set([...a.repos, ...b.repos])] }
}

// The empty GitHub searches before a search that looked where a file of it lies, when
// none there found anything and they look like a hunt for it: two or more, or one sharing
// a word with the query, as for greps; 0 otherwise.
function emptyGithubBefore(file: HitFile, window: LoopWindow, queryWords: Set<string>): number {
  const covering = (window.github ?? []).filter(one => githubCovers(one.scope, file.key))
  if (covering.some(one => one.outcome === 'found')) return 0
  const empty = covering.filter(one => one.outcome === 'empty')
  const isHunt = empty.length >= 2 || (empty.length === 1 && sharesWord(queryWords, tokens(empty[0]!.query)))
  return isHunt ? empty.length : 0
}

// What a search has achieved by now.
export function evaluate(search: SearchRecord): SearchEffects {
  const used = search.files.filter(file => file.use !== null)
  const discovered = used.filter(file => file.isFirstFinder && !file.isKnown)
  const { window } = search
  const queryWords = tokens(search.query)
  const patternWords = tokens(window.patterns.join(' '))
  const isEmptyHunt = window.empty >= 2 || (window.empty >= 1 && sharesWord(queryWords, patternWords))
  return {
    afterEmpty: discovered.length > 0 && window.nonEmpty === 0 && isEmptyHunt ? window.empty : 0,
    afterGithub: Math.max(0, ...discovered.map(file => emptyGithubBefore(file, window, queryWords))),
    byMeaning:
      queryWords.size >= 2 &&
      discovered.some(file => !sharesWord(queryWords, tokens(`${file.path} ${file.snippet.join(' ')}`))),
    exactLines: used.some(file => file.use!.exact),
    filesChanged: used.filter(file => file.use!.edited).length,
    usedFiles: used.length,
    cross: strongestCross(crossFiles(search)),
  }
}

// Effects never go away once shown: each field keeps the larger of the two.
export function mergeEffects(a: SearchEffects, b: SearchEffects): SearchEffects {
  return {
    afterEmpty: Math.max(a.afterEmpty, b.afterEmpty),
    afterGithub: Math.max(a.afterGithub ?? 0, b.afterGithub ?? 0),
    byMeaning: a.byMeaning || b.byMeaning,
    exactLines: a.exactLines || b.exactLines,
    filesChanged: Math.max(a.filesChanged, b.filesChanged),
    usedFiles: Math.max(a.usedFiles, b.usedFiles),
    cross: mergeCross(a.cross ?? null, b.cross ?? null),
  }
}

export const ZERO_COUNTS: EffectCounts = {
  searches: 0,
  used: 0,
  afterEmpty: 0,
  byMeaning: 0,
  exactLines: 0,
  multiFile: 0,
  filesChanged: 0,
  crossRepo: 0,
  afterGithub: 0,
}

// What turning `before` into `after` adds to the counts: a search counts once per effect.
export function countDelta(before: SearchEffects, after: SearchEffects): EffectCounts {
  const turnedOn = (was: boolean, is: boolean) => (!was && is ? 1 : 0)
  return {
    ...ZERO_COUNTS,
    used: turnedOn(before.usedFiles > 0, after.usedFiles > 0),
    afterEmpty: turnedOn(before.afterEmpty > 0, after.afterEmpty > 0),
    byMeaning: turnedOn(before.byMeaning, after.byMeaning),
    exactLines: turnedOn(before.exactLines, after.exactLines),
    multiFile: turnedOn(before.filesChanged >= 2, after.filesChanged >= 2),
    filesChanged: Math.max(0, after.filesChanged - before.filesChanged),
    crossRepo: turnedOn(Boolean(before.cross), Boolean(after.cross)),
    afterGithub: turnedOn((before.afterGithub ?? 0) > 0, (after.afterGithub ?? 0) > 0),
  }
}

export function addCounts(a: EffectCounts, b: EffectCounts): EffectCounts {
  const out = { ...a }
  for (const key of Object.keys(b) as (keyof EffectCounts)[]) out[key] = (a[key] ?? 0) + (b[key] ?? 0)
  return out
}

export function isZero(counts: EffectCounts): boolean {
  return Object.values(counts).every(value => value === 0)
}

const MAX_BADGES = 200

// The badges after the changed searches are evaluated again, and what that adds to the counts.
export function diffBadges(
  badges: Record<string, SearchEffects>,
  ledger: JbLedger,
  changed: string[],
): { badges: Record<string, SearchEffects>; delta: EffectCounts } {
  let next = badges
  let delta = ZERO_COUNTS
  for (const id of new Set(changed)) {
    const search = ledger.searches.find(one => one.id === id)
    if (!search) continue
    const before = badges[id] ?? NO_EFFECTS
    const after = mergeEffects(before, evaluate(search))
    if (JSON.stringify(after) === JSON.stringify(before)) continue
    if (next === badges) next = { ...badges }
    delete next[id]
    next[id] = after
    delta = addCounts(delta, countDelta(before, after))
  }
  const ids = Object.keys(next)
  if (ids.length > MAX_BADGES) {
    next = { ...next }
    for (const id of ids.slice(0, ids.length - MAX_BADGES)) delete next[id]
  }
  return { badges: next, delta }
}

// ---------- daily totals ----------

export type StoredEffects = { days: Record<string, EffectCounts> }

// The stored daily totals with `delta` added to `day`, days older than the newest `keep` dropped.
export function addToDay(stored: StoredEffects | undefined, day: string, delta: EffectCounts, keep = 30): StoredEffects {
  const days = { ...(stored?.days ?? {}) }
  days[day] = addCounts(days[day] ?? ZERO_COUNTS, delta)
  const kept = Object.keys(days).sort().slice(-keep)
  return { days: Object.fromEntries(kept.map(key => [key, days[key]!])) }
}

// ---------- trails ----------

// How a search delivered: the local searches before it, what it returned, and the reads
// and edits of its hits since.
export function trailOf(search: SearchRecord): SearchTrail {
  const queryWords = tokens(search.query)
  const discovered = search.files.filter(file => file.use !== null && file.isFirstFinder && !file.isKnown)
  return {
    turn: search.turn,
    query: search.query,
    hitCount: search.hitCount ?? search.files.length,
    fileCount: search.files.length,
    before: search.window.steps ?? [],
    uses: search.uses ?? [],
    target: discovered[0] ? shownPath(discovered[0]) : null,
    meaning:
      queryWords.size >= 2
        ? discovered
            .filter(file => !sharesWord(queryWords, tokens(`${file.path} ${file.snippet.join(' ')}`)))
            .map(shownPath)
        : [],
    cross: crossFiles(search).map(one => ({
      path: shownPath(one.file),
      repo: one.repo,
      level: one.level,
      words: one.words,
      into: one.into,
    })),
  }
}

export type TrailLine = {
  // `miss` an empty local search, `near` one that returned other files, `search`
  // the jbcontext call, `use` a read or edit of a hit, `meaning` a file found by
  // meaning.
  // `cross` a file of another repository that helped.
  kind: 'miss' | 'near' | 'search' | 'use' | 'meaning' | 'cross'
  mark: string
  text: string
  note: string
}

const MAX_LABEL = 64

function clip(text: string, max = MAX_LABEL): string {
  const line = text.replace(/\s+/g, ' ').trim()
  return line.length > max ? `${line.slice(0, max - 1)}…` : line
}

function lineSpan(lines: { start: number; end: number }): string {
  return lines.start === lines.end ? `${lines.start}` : `${lines.start}-${lines.end}`
}

// The marks lines start with. Like every character the mod draws, each is in WGL4 (Windows
// Glyph List 4), the set nearly every font has, coding fonts included; a mark outside it is
// drawn from a fallback font, in a shape that varies by terminal (`↳`, `⇄`, `✎`, `▸`, `✗`).
export const MARK = {
  effects: '└',
  miss: '×',
  near: '○',
  search: '●',
  read: '›',
  edit: '±',
  meaning: '≈',
  cross: '↔',
} as const

// The trail as lines: one per local search, the search, one per use, then the files it
// found by meaning.
export function describeTrail(trail: SearchTrail): TrailLine[] {
  const out: TrailLine[] = []
  for (const step of trail.before) {
    if (step.outcome === 'empty') {
      out.push({ kind: 'miss', mark: MARK.miss, text: clip(step.label), note: 'nothing found' })
      continue
    }
    const named = step.files === 0 ? 'output' : plural(step.files, 'file')
    const notTarget = trail.target && !step.sample.includes(trail.target) ? `, not ${trail.target}` : ''
    out.push({ kind: 'near', mark: MARK.near, text: clip(step.label), note: `${named}${notTarget}` })
  }
  out.push({
    kind: 'search',
    mark: MARK.search,
    text: `jbcontext search "${clip(trail.query, MAX_LABEL - 20)}"`,
    note: `${plural(trail.hitCount, 'hit')} in ${plural(trail.fileCount, 'file')}`,
  })
  for (const use of trail.uses) {
    const where = use.lines ? `:${lineSpan(use.lines)}` : use.kind === 'read' ? ' (whole file)' : ''
    const hit = `hit #${use.rank}${use.hit ? `, lines ${lineSpan(use.hit)}` : ''}`
    out.push({
      kind: 'use',
      mark: use.kind === 'edit' ? MARK.edit : MARK.read,
      text: `${use.tool} ${use.path}${where}`,
      note: use.exact ? `${hit} · on the hit` : hit,
    })
  }
  for (const path of trail.meaning) {
    out.push({ kind: 'meaning', mark: MARK.meaning, text: path, note: 'no word of the query in its path or snippet' })
  }
  for (const one of trail.cross ?? []) {
    const names = one.words.join(', ')
    const note =
      one.level === 'defined'
        ? `defines ${names}${one.into ? `, now used in ${one.into}` : ', where searches for it came up empty'}`
        : `${CROSS_TEXT[one.level]} (${one.repo})`
    out.push({ kind: 'cross', mark: MARK.cross, text: one.path, note })
  }
  return out
}

// ---------- text ----------

function plural(count: number, word: string, many = `${word}s`): string {
  return `${count} ${count === 1 ? word : many}`
}

const CROSS_TEXT: Record<CrossLevel, string> = {
  changed: 'changed in another repo',
  defined: 'defined in another repo',
  read: 'read in another repo',
}

function repoList(repos: string[]): string {
  return repos.length <= 2 ? repos.join(', ') : `${repos.slice(0, 2).join(', ')} +${repos.length - 2}`
}

// The line under a search's row: what it achieved, or null when nothing yet.
export function describeEffects(effects: SearchEffects): string | null {
  const parts: string[] = []
  if (effects.cross) parts.push(`${CROSS_TEXT[effects.cross.level]} (${repoList(effects.cross.repos)})`)
  if ((effects.afterGithub ?? 0) > 0) parts.push(`found after ${plural(effects.afterGithub!, 'empty GitHub search', 'empty GitHub searches')}`)
  if (effects.afterEmpty > 0) parts.push(`found after ${plural(effects.afterEmpty, 'empty grep')}`)
  if (effects.byMeaning) parts.push('found by meaning, not by name')
  if (effects.exactLines) parts.push('exact lines')
  if (effects.filesChanged >= 2) parts.push(`${effects.filesChanged} files changed`)
  return parts.length === 0 ? null : `${MARK.effects} ${parts.join(' · ')}`
}

// The band's line: what this turn's searches achieved, or null when nothing yet.
export function describeTurnEffects(counts: EffectCounts): string | null {
  const parts: string[] = []
  if ((counts.afterGithub ?? 0) > 0) parts.push(`${counts.afterGithub} found after empty GitHub searches`)
  if (counts.afterEmpty > 0) parts.push(`${counts.afterEmpty} found after empty greps`)
  if (counts.byMeaning > 0) parts.push(`${counts.byMeaning} found by meaning`)
  if (counts.exactLines > 0) parts.push(`${counts.exactLines} at the exact lines`)
  if (counts.multiFile > 0) parts.push(`${plural(counts.multiFile, 'search')} → several files changed`)
  if ((counts.crossRepo ?? 0) > 0) parts.push(`${counts.crossRepo} from another repo`)
  return parts.length === 0 ? null : `jbcontext delivered: ${parts.join(' · ')}`
}
