// The repositories of the session's workspace, as `jbcontext search` discovers them: the
// checkout the session runs in, or an umbrella folder's checkouts (its `.jbcontext.json`
// list, else those found two levels down). Pure; the session's files are read in register.

import { type ParsedHit, toRepoPath } from './effects'
import { normalizeRepo } from './model'

export type WorkspaceRepo = {
  // The checkout folder's name, as multi-repo search output labels its hits.
  name: string
  // Relative to the workspace root; '' for the root itself.
  dir: string
  // Its repositoryId (`github.com/org/repo`), when it has a remote.
  key: string | null
  // False for a remote-only entry, which has no files here.
  isLocal: boolean
}

export type Workspace = {
  root: string
  // The repository the session runs in; null in an umbrella folder above them all.
  cwdRepo: string | null
  // The session's directory relative to the root.
  cwdDir: string
  repos: WorkspaceRepo[]
}

export type DeclaredEntry = { path: string | null; url: string | null }

export const SHARED_CONFIGS = ['.jbcontext.json', '.ai/.jbcontext.json', '.agents/.jbcontext.json']
export const SCAN_SKIP = new Set(['node_modules', 'build', 'target', 'out', 'dist', 'venv', '.venv'])
export const MAX_REPOS = 32

function isGitUrl(text: string): boolean {
  return /^[a-z][a-z0-9+.-]*:\/\//i.test(text) || /^[^@\s/]+@[^:\s]+:/.test(text)
}

export function cleanDir(path: string): string {
  return path.replace(/^\.\/+/, '').replace(/\/+$/, '').replace(/^\.$/, '')
}

// A `repositories` list's entries, those that stay inside the root; null without a list.
export function declaredEntries(config: unknown): DeclaredEntry[] | null {
  const list = (config as { repositories?: unknown } | null)?.repositories
  if (!Array.isArray(list)) return null
  const entries: DeclaredEntry[] = []
  for (const entry of list) {
    if (typeof entry === 'string') entries.push(isGitUrl(entry) ? { path: null, url: entry } : { path: entry, url: null })
    else if (entry && typeof entry === 'object') {
      const record = entry as { path?: unknown; gitRemoteUrl?: unknown }
      const path = typeof record.path === 'string' ? record.path : null
      const url = typeof record.gitRemoteUrl === 'string' ? record.gitRemoteUrl : null
      if (path !== null || url !== null) entries.push({ path, url })
    }
  }
  return entries.filter(entry => entry.path === null || (!entry.path.startsWith('/') && !entry.path.split('/').includes('..')))
}

// The name a remote-only entry is labelled with: the URL's last segment, `.git` dropped.
export function urlName(url: string): string {
  return normalizeRepo(url).split('/').pop() ?? url
}

export function baseName(path: string): string {
  return path.replace(/\/+$/, '').split('/').pop() ?? path
}

// The local repository a root-relative path lies in: the deepest one holding it.
export function repoOfPath(workspace: Workspace | null, path: string): WorkspaceRepo | null {
  if (workspace === null || path.startsWith('/')) return null
  let best: WorkspaceRepo | null = null
  for (const repo of workspace.repos) {
    if (!repo.isLocal) continue
    if (repo.dir !== '' && path !== repo.dir && !path.startsWith(`${repo.dir}/`)) continue
    if (best === null || repo.dir.length > best.dir.length) best = repo
  }
  return best
}

function join(dir: string, path: string): string {
  const clean = path.replace(/^\.\//, '')
  return dir === '' ? clean : `${dir}/${clean}`
}

function isWithin(dir: string, inner: string): boolean {
  return dir === '' || inner === dir || inner.startsWith(`${dir}/`)
}

// A search hit as the workspace names it: the path made relative to the root and the
// label dropped when it names a local repository, which repository noted; others as they were.
// `searchDir` is the directory the search ran in, relative to the root: from inside a
// checkout the CLI searches that checkout alone and names its paths from its root.
export function placeHit(hit: ParsedHit, workspace: Workspace | null, searchDir = workspace?.cwdDir ?? ''): ParsedHit {
  if (workspace === null) return hit
  if (hit.label === null) {
    const home = repoOfPath(workspace, searchDir || '.')
    const path = hit.path.startsWith('/') ? toRepoPath(hit.path, workspace.root) : join(home?.dir ?? '', hit.path)
    if (path === null) return hit
    const repo = repoOfPath(workspace, path)
    return { ...hit, path, inRepo: repo?.name ?? null, key: repo?.key ?? null }
  }
  const label = hit.label
  const byName = workspace.repos.find(repo => repo.name === label) ?? workspace.repos.find(repo => repo.name.toLowerCase() === label.toLowerCase())
  const key = normalizeRepo(label)
  const repo = byName ?? workspace.repos.find(one => one.key !== null && one.key === key)
  if (!repo) return hit
  // A repository declared by its URL alone: its files are read through GitHub.
  if (!repo.isLocal) return repo.key ? { ...hit, label: repo.key, inRepo: repo.name, remote: repo.key, key: repo.key } : hit
  let path: string | null
  if (hit.path.startsWith('/')) path = toRepoPath(hit.path, workspace.root)
  // `--json-output` and a session inside the checkout name paths from the repository's root;
  // text output names a checkout below the session's directory by its relative folder.
  else if (!byName || isWithin(repo.dir, searchDir)) path = join(repo.dir, hit.path)
  else path = join(searchDir, hit.path)
  return path === null ? hit : { ...hit, label: null, path, inRepo: repo.name, key: repo.key }
}

// The checkout here of a repository, by its key (`github.com/org/repo`), if any.
export function checkoutOf(workspace: Workspace | null, key: string): WorkspaceRepo | null {
  return workspace?.repos.find(repo => repo.isLocal && repo.key === key) ?? null
}

// A repository's file as the workspace names it, when that repository is checked out here
// (the session's own one with no workspace): read through GitHub, it is still that file.
export function checkedOutPath(workspace: Workspace | null, repoKey: string | null, key: string, path: string): { path: string; repo: string | null } | null {
  const checkout = checkoutOf(workspace, key)
  if (checkout) return { path: join(checkout.dir, path), repo: checkout.name }
  return workspace === null && key === repoKey ? { path: path.replace(/^\.\//, ''), repo: null } : null
}

// A hit of `jbcontext search --git-remote-url <url>`: named from that repository's root,
// without a label. A workspace checkout of that repository places it like its own hits;
// any other is a remote hit, labelled by its repositoryId.
export function placeRemoteHit(hit: ParsedHit, url: string, workspace: Workspace | null): ParsedHit {
  const key = normalizeRepo(url)
  const checkout = checkoutOf(workspace, key)
  if (checkout) return { ...hit, label: null, path: join(checkout.dir, hit.path), inRepo: checkout.name, key }
  return { ...hit, label: key, inRepo: urlName(url), remote: key, key }
}

// A hit of a search run with `--project-path` outside the workspace: its files are none of
// the workspace's, so the label names the directory and no read here matches it.
export function placeElsewhere(hit: ParsedHit, dir: string): ParsedHit {
  return { ...hit, label: dir, inRepo: null, remote: null, key: null }
}

// The value of a `jbcontext search` option, `--name value` or `--name=value`, if given.
function optionOf(command: string, name: string): string | null {
  const match = new RegExp(`${name}(?:=|\\s+)(?:"([^"]+)"|'([^']+)'|(\\S+))`).exec(command)
  return match ? (match[1] ?? match[2] ?? match[3] ?? null) : null
}

// The repository a `jbcontext search` command scopes to with `--git-remote-url`, if any.
export function remoteUrlOf(command: string): string | null {
  return optionOf(command, '--git-remote-url')
}

// The checkout a `jbcontext search` command searches with `--project-path`, if any.
export function projectPathOf(command: string): string | null {
  return optionOf(command, '--project-path')
}
