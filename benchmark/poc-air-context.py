#!/usr/bin/env python3
"""Air Context PoC benchmark: runs task templates on a repository with and without Air Context and
reports the difference. See README.md.

  poc-air-context.py check  <templates.json> --repo <url|clone> [--revision <ref>]
  poc-air-context.py run    <templates.json> --repo <url|clone> [options]
  poc-air-context.py report <results-dir>
  poc-air-context.py cleanup [--home <dir>] [--repo <url|clone>] [--dry-run] [--yes]
"""

from __future__ import annotations

import argparse
import atexit
import datetime as dt
import glob
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid

TOOL_VERSION = "1.0"
IS_WIN = os.name == "nt"

# --- Repository criteria
# User-mode remote index limits; bigger repositories need `jbcontext --ci index`.
REMOTE_MAX_KB = 1_000_000
REMOTE_MAX_CLUSTERS = 50_000
# LOC estimate, as the CLI makes it: source bytes / 40.
BYTES_PER_LINE = 40
MAX_SOURCE_FILE_BYTES = 5 * 1024 * 1024
SKIP_DIRS = {"node_modules", "build", "out", "dist", "target", "venv", "__pycache__", "vendor", "Pods"}
BINARY_EXT = {
    "png", "jpg", "jpeg", "gif", "ico", "icns", "bmp", "webp", "svgz", "pdf", "zip", "gz", "tgz", "bz2",
    "xz", "7z", "rar", "jar", "war", "ear", "class", "so", "dylib", "dll", "exe", "bin", "dat", "o", "a",
    "lib", "pyc", "woff", "woff2", "ttf", "otf", "eot", "mp3", "mp4", "mov", "avi", "wav", "ogg", "psd",
    "sketch", "fig", "db", "sqlite", "iso", "dmg", "pkg", "deb", "rpm", "keystore", "jks", "p12",
}
# Size classes by LOC (upper bounds); XXS also needs < 15 MB.
SIZE_LABELS = [("XXS", 300_000), ("XS", 1_000_000), ("S", 2_000_000), ("M", 10_000_000), ("L", 24_000_000)]
XXS_MAX_KB = 15_000
# Below M, Air Context's savings can be too small to see.
VISIBLE_FROM = "M"

# Pinned snapshot only: the local overlay is per repository, so edits in another clone would leak in.
OVERLAY_OFF = {"JBCONTEXT_DISABLE_LOCAL_OVERLAY": "1"}

# The PoC home holds checkouts/ and .active/: one locked file per check or run in progress, so cleanup leaves their
# files alone. Homes other than the default are listed in PLACES_FILE in the default home, so cleanup finds them all.
DEFAULT_HOME = "~/air-context-poc"
HOME_ENV = "POC_AIR_CONTEXT_HOME"
PLACES_FILE = "places.json"
# Cleanup removes only what carries one of these marks: a checkout this script created, a directory it created.
CHECKOUT_MARKER = "air-context-poc.json"  # in the checkout's .git
OWNED_DIR_MARKER = ".created-by-poc-air-context"
# Files a file manager drops into a folder it shows; they don't keep a folder from counting as empty.
FILE_MANAGER_FILES = {".DS_Store", "Thumbs.db", "desktop.ini"}
CHECKOUT_NAME_RE = re.compile(r".+-[0-9a-f]{12}")
TEMP_PREFIX = "poc-air-context-"
WARMUP_PROMPT = "hi"
# A run during which the computer slept longer than this is marked interrupted and runs again.
SLEEP_GAP_S = 60
RESULTS_LOCK = ".run.lock"  # in the results directory: one run writes there at a time
ARMS = ("with", "without")
SHA_RE = re.compile(r"[0-9a-f]{40}")

# USD per 1M tokens: input, cache read, cache write (5 min), output. Splits Claude Code's own cost into
# phases; Codex sessions are priced from it.
PRICES = {
    "claude-fable-5-2": (8.0, 0.20, 10.0, 40.0),
    "claude-mythos-5-2": (8.0, 0.20, 10.0, 40.0),
    "claude-opus-5-5": (4.0, 0.20, 5.0, 20.0),
    "claude-opus-5": (5.0, 0.50, 6.25, 25.0),
    "claude-sonnet-5-5": (2.0, 0.10, 2.50, 10.0),
    "claude-sonnet-5": (2.0, 0.20, 2.50, 10.0),
    "claude-haiku-5-5": (0.10, 0.01, 0.125, 0.50),
    "claude-opus-4-8": (5.0, 0.50, 6.25, 25.0),
    "claude-sonnet-4-6": (3.0, 0.30, 3.75, 15.0),
    "claude-haiku-4-5": (1.0, 0.10, 1.25, 5.0),
    "gpt-6.2-sol": (2.0, 0.10, 0.0, 10.0),
    "gpt-6.2-astra": (8.0, 0.40, 0.0, 40.0),
    "gpt-6.1-sol": (2.0, 0.10, 0.0, 10.0),
    "gpt-6.1-terra": (1.0, 0.05, 0.0, 5.0),
    "gpt-6-sol": (2.0, 0.20, 0.0, 10.0),
    "gpt-6-astra": (10.0, 1.0, 0.0, 50.0),
    "gpt-6-luna": (0.10, 0.01, 0.0, 0.50),
    "gpt-5.5": (5.0, 0.50, 0.0, 30.0),
}


class Fail(Exception):
    """A step failed; the message is meant for the user."""


# --- Small helpers

def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


# Detailed log (run.log / check.log): the terminal output plus commands, session steps and tracebacks.
_LOG: dict = {}
_SECRETS = [(re.compile(r"(://)[^/\s@]+@"), r"\1***@"),
            (re.compile(r"\b(gh[pousr]_|github_pat_|sk-ant-|xox[abp]-)[A-Za-z0-9_-]{8,}"), r"\1***")]


def redact(text: str) -> str:
    for pat, rep in _SECRETS:
        text = pat.sub(rep, text)
    return text


class _Tee:
    """A terminal stream that also writes into the detailed log."""
    def __init__(self, stream, f):
        self.stream, self.f = stream, f

    def write(self, s: str) -> int:
        self.stream.write(s)
        try:
            self.f.write(redact(s))
        except ValueError:
            pass
        return len(s)

    def flush(self) -> None:
        self.stream.flush()
        try:
            self.f.flush()
        except ValueError:
            pass

    def __getattr__(self, name):
        return getattr(self.stream, name)


def start_log(path: str) -> None:
    """Append this invocation to the log at path and mirror the terminal into it."""
    if _LOG.get("path") == path:
        return
    f = open(path, "a", encoding="utf-8", buffering=1)
    _LOG.update(path=path, f=f)
    sys.stdout, sys.stderr = _Tee(sys.__stdout__, f), _Tee(sys.__stderr__, f)
    f.write(redact(f"\n===== {dt.datetime.now().astimezone().isoformat(timespec='seconds')}  poc-air-context "
                   f"{TOOL_VERSION}\nargv: {shlex.join(sys.argv)}\ncwd: {os.getcwd()}\n"
                   f"python {platform.python_version()} on {platform.platform()}\n\n"))


def detail(msg: str) -> None:
    """A line for the detailed log only."""
    f = _LOG.get("f")
    if f:
        try:
            f.write(redact(f"[{time.strftime('%H:%M:%S')}] {msg}\n"))
        except ValueError:
            pass


def indent(text: str, n: int = 4) -> str:
    return "\n".join(" " * n + line for line in text.splitlines())


def short_cmd(cmd: list[str]) -> str:
    head = [os.path.basename(cmd[0])] + [c if len(c) < 60 else c[:57] + "…" for c in cmd[1:4]]
    return " ".join(head) + (" …" if len(cmd) > 4 else "")


def run(cmd: list[str], cwd: str | None = None, env: dict | None = None, timeout: float | None = None,
        check: bool = True) -> subprocess.CompletedProcess:
    t0 = time.monotonic()
    where = f"  (in {cwd})" if cwd else ""
    try:
        p = subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        detail(f"$ {shlex.join(cmd)}{where} -> command not found")
        raise Fail(f"command not found: {cmd[0]}")
    except subprocess.TimeoutExpired:
        detail(f"$ {shlex.join(cmd)}{where} -> timed out after {timeout:.0f} s")
        raise Fail(f"{short_cmd(cmd)} timed out after {timeout:.0f} s")
    detail(f"$ {shlex.join(cmd)}{where} -> exit {p.returncode} in {time.monotonic() - t0:.1f} s"
           + (f"\n{indent(tail(p, 4000))}" if p.returncode != 0 and tail(p) else ""))
    if check and p.returncode != 0:
        raise Fail(f"{short_cmd(cmd)} exited {p.returncode}: {tail(p)}")
    return p


def tail(p: subprocess.CompletedProcess, n: int = 1200) -> str:
    text = (p.stderr or "").strip() or (p.stdout or "").strip()
    return re.sub(r"\x1b\[[0-9;]*m", "", text)[-n:]


def git(args: list[str], cwd: str | None = None, **kw) -> subprocess.CompletedProcess:
    return run(["git", *args], cwd=cwd, **kw)


def copy_transcripts(src: str, dest: str) -> None:
    """Copies an agent's transcripts; a failed copy costs only the transcripts, never the run."""
    if not os.path.isdir(src):
        return
    try:
        shutil.copytree(src, dest, dirs_exist_ok=True)
    except (shutil.Error, OSError) as e:
        log(f"    WARN  could not keep every transcript from {src}: {str(e)[:300]}")


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: str, obj) -> None:
    """Atomic: a unique temp file, then a replace (retried while a reader holds the file open on Windows)."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=os.path.basename(path) + ".",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2, ensure_ascii=False)
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if not IS_WIN or attempt == 19:
                    raise
                time.sleep(0.1)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def first_line(cmd: list[str]) -> str | None:
    try:
        out = run(cmd, timeout=60, check=False).stdout.strip()
        return out.splitlines()[0] if out else None
    except Fail:
        return None


def fmt_int(n: float) -> str:
    return f"{n:,.0f}"


def fmt_dur(s: float | None) -> str:
    if s is None:
        return "–"
    if s < 90:
        return f"{s:.0f} s"
    m, sec = divmod(int(round(s)), 60)
    return f"{m // 60}:{m % 60:02d}:{sec:02d}" if m >= 60 else f"{m}:{sec:02d}"


def fmt_usd(v: float | None) -> str:
    return "–" if v is None else f"${v:.2f}" if v >= 0.1 else f"${v:.3f}"


def pct_saved(with_v: float | None, without_v: float | None) -> float | None:
    if with_v is None or not without_v:
        return None
    return 1.0 - with_v / without_v


def fmt_pct(p: float | None) -> str:
    return "–" if p is None else f"{-p * 100:+.0f}%"


def median(values):
    vals = [v for v in values if v is not None]
    return statistics.median(vals) if vals else None


def strip_ansi(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


# --- Pricing

def price_for(model: str | None, prices: dict) -> tuple | None:
    if not model:
        return None
    m = re.sub(r"\[.*\]$", "", model.split("/")[-1].strip().lower())
    m = re.sub(r"-\d{8}$", "", m)
    if m in prices:
        return tuple(prices[m])
    for key in sorted(prices, key=len, reverse=True):
        if m.startswith(key):
            return tuple(prices[key])
    return None


def claude_message_cost(usage: dict | None, model: str | None, prices: dict) -> float | None:
    p = price_for(model, prices)
    if not p or not usage:
        return None
    write = usage.get("cache_creation_input_tokens") or 0
    write_1h = min(write, ((usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0))
    return ((usage.get("input_tokens") or 0) * p[0] + (usage.get("cache_read_input_tokens") or 0) * p[1]
            + (write - write_1h) * p[2] + write_1h * p[0] * 2 + (usage.get("output_tokens") or 0) * p[3]) / 1e6


def codex_call_cost(usage: dict | None, model: str | None, prices: dict) -> float | None:
    p = price_for(model, prices)
    if not p or not usage:
        return None
    cached = usage.get("cached_input_tokens") or 0
    fresh = max(0, (usage.get("input_tokens") or 0) - cached)
    return (fresh * p[0] + cached * p[1] + (usage.get("output_tokens") or 0) * p[3]) / 1e6


# --- Templates

def load_templates(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except OSError as e:
        raise Fail(f"cannot read {path}: {e}")
    except ValueError as e:
        raise Fail(f"{path} is not valid JSON: {e}")
    if isinstance(data, list):
        data = {"templates": data}
    items = data.get("templates") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        raise Fail(f"{path}: no templates (expected {{\"templates\": [...]}})")
    out, seen = [], set()
    for i, t in enumerate(items, 1):
        if not isinstance(t, dict):
            raise Fail(f"{path}: template #{i} is not an object")
        tid = str(t.get("id") or f"t{i}")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", tid):
            raise Fail(f"template id {tid!r}: use letters, digits, '.', '_' or '-'")
        if tid in seen:
            raise Fail(f"duplicate template id {tid!r}")
        seen.add(tid)
        if not str(t.get("prompt") or "").strip():
            raise Fail(f"template {tid}: missing prompt")
        expected = t.get("expected_files") or []
        if isinstance(expected, str):
            expected = [expected]
        out.append({
            "id": tid,
            "title": str(t.get("title") or ""),
            "prompt": str(t["prompt"]).strip(),
            "expected_files": [str(e) for e in expected if str(e).strip()],
        })
    stray = sorted({k for t in [data, *items] for k in ("repo", "revision") if k in t})
    if stray:
        raise Fail(f"{path}: {' and '.join(stray)} in a templates file; it holds tasks only. Pass the repository "
                   "as --repo <url|clone> and the revision as --revision <sha|branch|tag>")
    return out


# --- Repository, revision, checkout

def resolve_source(repo: str) -> dict:
    """{"url": origin URL or None, "local": local clone path or None}."""
    path = os.path.expanduser(repo)
    if os.path.isdir(path):
        top = git(["rev-parse", "--show-toplevel"], cwd=path).stdout.strip()
        url = git(["remote", "get-url", "origin"], cwd=top, check=False).stdout.strip() or None
        return {"url": url, "local": os.path.realpath(top)}
    return {"url": repo, "local": None}


def resolve_revision(src: dict, revision: str | None) -> tuple[str, str]:
    """(sha, label). No revision means the default branch head."""
    if src["local"]:
        refs = [revision] if revision else ["refs/remotes/origin/HEAD", "HEAD"]
        for ref in refs:
            p = git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=src["local"], check=False)
            if p.returncode == 0:
                label = revision
                if not label:
                    sym = git(["symbolic-ref", "--short", "-q", ref], cwd=src["local"], check=False).stdout.strip()
                    label = sym or ref
                return p.stdout.strip(), label
        raise Fail(f"{src['local']}: cannot resolve revision {revision or 'origin/HEAD'}")
    if revision and SHA_RE.fullmatch(revision.lower()):
        return revision.lower(), revision
    if revision and re.fullmatch(r"[0-9a-fA-F]{7,39}", revision):
        raise Fail(f"revision {revision}: give the full 40-character sha for a remote repository")
    out = git(["ls-remote", "--symref", src["url"], revision or "HEAD"], timeout=180).stdout
    rows = [line.split("\t", 1) for line in out.splitlines() if "\t" in line]
    sha, label = None, revision
    if not revision:
        branch = next((a[len("ref: "):] for a, b in rows if a.startswith("ref: ") and b == "HEAD"), "HEAD")
        sha = next((a for a, b in rows if b == "HEAD" and SHA_RE.fullmatch(a)), None)
        label = branch.replace("refs/heads/", "")
    else:
        refs = {b: a for a, b in rows if SHA_RE.fullmatch(a)}
        for name in (f"refs/tags/{revision}^{{}}", f"refs/heads/{revision}", f"refs/tags/{revision}", revision):
            if name in refs:
                sha = refs[name]
                break
    if not sha:
        raise Fail(f"{src['url']}: no ref {revision or 'HEAD'}")
    return sha, label


def repo_slug(src: dict) -> str:
    base = (src["url"] or src["local"] or "repo").rstrip("/")
    name = re.sub(r"\.git$", "", base.split("/")[-1].split(":")[-1]) or "repo"
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name)


def make_private_dirs(path: str) -> list[str]:
    """os.makedirs that gives each directory it creates to the user alone (0700): they hold the customer's code.
    Returns the directories it created, outermost first."""
    created, cur = [], os.path.abspath(path)
    while not os.path.isdir(cur):
        created.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    for d in reversed(created):
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
    return list(reversed(created))


def make_owned_dirs(path: str) -> None:
    """make_private_dirs that also marks each directory it creates, so cleanup removes exactly those."""
    for d in make_private_dirs(path):
        open(os.path.join(d, OWNED_DIR_MARKER), "a", encoding="utf-8").close()


def poc_home(args) -> str:
    return os.path.realpath(os.path.expanduser(getattr(args, "home", None) or os.environ.get(HOME_ENV) or DEFAULT_HOME))


def checkouts_dir(home: str) -> str:
    return os.path.join(home, "checkouts")


def default_home() -> str:
    return os.path.realpath(os.path.expanduser(DEFAULT_HOME))


def remember_places(args) -> None:
    """Lists a home other than the default in the default home, for cleanup."""
    home = poc_home(args)
    if home == default_home():
        return
    make_owned_dirs(default_home())
    path = os.path.join(default_home(), PLACES_FILE)
    with places_lock():
        places = read_json(path, {}) or {}
        homes = places.get("homes") if isinstance(places, dict) and isinstance(places.get("homes"), list) else []
        if home not in homes:
            write_json(path, {"homes": homes + [home]})


class places_lock:
    """Serializes read-modify-write of places.json across processes."""

    def __enter__(self):
        path = os.path.join(default_home(), PLACES_FILE + ".lock")
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + 30
        while not _try_lock(self.fd):
            if time.monotonic() > deadline:
                os.close(self.fd)
                raise Fail(f"{path} stayed locked for 30 s; is another poc-air-context process stuck?")
            time.sleep(0.1)
        return self

    def __exit__(self, *exc):
        os.close(self.fd)  # releases the lock; the file stays until cleanup tidies the default home


def checkout_marker(path: str) -> str:
    return os.path.join(path, ".git", CHECKOUT_MARKER)


def read_checkout_marker(path: str) -> dict | None:
    m = read_json(checkout_marker(path))
    return m if isinstance(m, dict) and m.get("tool") == "poc-air-context" else None


def update_checkout_marker(path: str, **fields) -> None:
    """Adds fields to the mark of a checkout this script created; a checkout without one is left alone."""
    m = read_checkout_marker(path)
    if m is not None:
        m.update(fields)
        write_json(checkout_marker(path), m)


def prepare_checkout(parent: str, src: dict, sha: str, depth: int, ref: str | None = None) -> tuple[str, str]:
    """A clean checkout of sha with origin set. A local clone lends only its objects, not its refs or edits."""
    path = os.path.join(os.path.realpath(os.path.expanduser(parent)), f"{repo_slug(src)}-{sha[:12]}")
    if os.path.isdir(os.path.join(path, ".git")):
        head = git(["rev-parse", "HEAD"], cwd=path, check=False).stdout.strip()
        if head != sha:
            fix = "run `cleanup --revision " + sha[:12] + "`" if read_checkout_marker(path) else "delete it"
            raise Fail(f"{path} is at {head[:12] or 'no commit'}, expected {sha[:12]}; {fix} and re-run")
        speed_up_git(path)
        log(f"  resetting the existing checkout {short_home(path)} to {sha[:12]} (git reset --hard, git clean)…")
        with heartbeat("still resetting the checkout", every=30):
            reset_checkout(path, sha)
        return path, "reused"
    if os.path.isdir(path) and os.listdir(path):
        raise Fail(f"{path} exists and is not a git checkout; move or delete it and re-run")
    make_owned_dirs(os.path.dirname(path))
    make_private_dirs(path)
    git(["init", "-q"], cwd=path)
    # Marked before the fetch, so a checkout left half-made by a failure is still cleaned up.
    write_json(checkout_marker(path), {
        "tool": "poc-air-context", "version": TOOL_VERSION,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "url": redact(src["url"] or ""), "local": src["local"], "sha": sha, "ref": ref,
    })
    if src["url"]:
        git(["remote", "add", "origin", src["url"]], cwd=path)
    if src["local"]:
        common = git(["rev-parse", "--git-common-dir"], cwd=src["local"]).stdout.strip()
        objects = os.path.realpath(os.path.join(src["local"], common, "objects"))
        # newline="\n": git would read a Windows "\r\n" as part of the path.
        with open(os.path.join(path, ".git", "objects", "info", "alternates"), "w", encoding="utf-8", newline="\n") as f:
            f.write(objects + "\n")
        how = f"objects shared from {src['local']}"
    else:
        fetch = ["fetch", "-q", "--no-tags"] + (["--depth", str(depth)] if depth > 0 else []) + ["origin", sha]
        log(f"  downloading {sha[:12]}" + (f" (depth {depth})" if depth > 0 else " with its full history")
            + f" from {redact(src['url'])}; a large repository takes many minutes, and git prints no progress here. "
              "Passing a local clone as --repo skips the download")
        t0 = time.monotonic()
        try:
            with heartbeat("still downloading", every=30):
                git(fetch, cwd=path, timeout=4 * 3600)
            how = f"fetched {sha[:12]}" + (f" (depth {depth})" if depth > 0 else "")
        except Fail as e:
            log(f"  fetching {sha[:12]} by id failed ({e}); downloading all branches instead, which takes longer")
            with heartbeat("still downloading all branches", every=30):
                git(["fetch", "-q", "--no-tags", "origin", "+refs/heads/*:refs/remotes/origin/*"], cwd=path,
                    timeout=4 * 3600)
            how = "fetched all branches"
        log(f"  downloaded in {fmt_dur(time.monotonic() - t0)}")
    speed_up_git(path)
    files = git(["ls-tree", "-r", "-z", "--name-only", sha], cwd=path, timeout=600).stdout.count("\0")
    log(f"  writing {fmt_int(files)} files into {short_home(path)} (git checkout); a large repository takes minutes, "
        "and git prints no progress here")
    t0 = time.monotonic()
    with heartbeat("still writing files", every=30):
        git(["-c", "advice.detachedHead=false", "checkout", "-q", "--detach", sha], cwd=path, timeout=3600)
    log(f"  wrote {fmt_int(files)} files in {fmt_dur(time.monotonic() - t0)}")
    # No refs beyond HEAD, so `git log --all` cannot reach the fix.
    for ref in git(["for-each-ref", "--format=%(refname)"], cwd=path).stdout.split():
        git(["update-ref", "-d", ref], cwd=path)
    return path, how


def save_diff(path: str, dest: str) -> None:
    """The agent's changes, untracked files included (reset_checkout drops them next)."""
    try:
        git(["add", "-A", "--intent-to-add"], cwd=path, timeout=600)
        diff = git(["diff", "--binary", "HEAD"], cwd=path, timeout=600).stdout
    except Fail as e:
        diff = f"# diff failed: {e}\n"
    if diff:
        with open(dest, "w", encoding="utf-8") as f:
            f.write(diff)


def speed_up_git(path: str) -> None:
    """Untracked cache and fsmonitor: status and reset get much faster on a monorepo."""
    git(["config", "core.untrackedCache", "true"], cwd=path, check=False)
    if sys.platform in ("darwin", "win32"):
        git(["config", "core.fsmonitor", "true"], cwd=path, check=False)
    if IS_WIN:
        # Deep paths past 260 characters, and files byte for byte as committed.
        git(["config", "core.longpaths", "true"], cwd=path, check=False)
        git(["config", "core.autocrlf", "false"], cwd=path, check=False)


def stop_git_monitor(path: str) -> None:
    git(["fsmonitor--daemon", "stop"], cwd=path, check=False, timeout=60)


def reset_checkout(path: str, sha: str, quick: bool = False) -> None:
    """Back to a pristine sha. quick: skip when HEAD is sha and status is clean (only around the warm-up)."""
    if quick:
        head = git(["rev-parse", "HEAD"], cwd=path, check=False).stdout.strip()
        status = git(["status", "--porcelain", "-z"], cwd=path, check=False, timeout=3600)
        if head == sha and status.returncode == 0 and not status.stdout:
            return
    git(["reset", "-q", "--hard", sha], cwd=path, timeout=3600)
    git(["clean", "-q", "-f", "-d", "-x"], cwd=path, timeout=3600)


def estimate_size(path: str) -> dict:
    out = git(["ls-tree", "-r", "-l", "-z", "HEAD"], cwd=path, timeout=600).stdout
    total = files = 0
    for rec in out.split("\0"):
        if "\t" not in rec:
            continue
        meta, rel = rec.split("\t", 1)
        parts = meta.split()
        if len(parts) < 4 or parts[1] != "blob" or not parts[3].isdigit():
            continue
        size = int(parts[3])
        dirs = rel.split("/")[:-1]
        if any(d in SKIP_DIRS or d.startswith(".") for d in dirs):
            continue
        ext = rel.rsplit(".", 1)[-1].lower() if "." in os.path.basename(rel) else ""
        if size > MAX_SOURCE_FILE_BYTES or ext in BINARY_EXT:
            continue
        total += size
        files += 1
    loc = total // BYTES_PER_LINE
    bucket = next((name for name, max_loc in SIZE_LABELS if loc < max_loc), "XL")
    if bucket == "XXS" and total // 1000 >= XXS_MAX_KB:
        bucket = "XS"
    return {"source_kb": total // 1000, "source_files": files, "est_loc": loc, "bucket": bucket}


# --- jbcontext

class heartbeat:
    """Logs `msg` with the elapsed time every `every` seconds while a long step runs."""

    def __init__(self, msg: str, every: float = 60):
        self.msg, self.every, self.stop = msg, every, threading.Event()

    def __enter__(self):
        t0 = time.monotonic()

        def beat():
            while not self.stop.wait(self.every):
                log(f"  {self.msg}… {fmt_dur(time.monotonic() - t0)}")

        threading.Thread(target=beat, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.stop.set()


JBC_INSTALL = ("Invoke-WebRequest https://download.jetbrains.com/jetbrains-context/release/download-jbcontext.ps1 "
               "-OutFile download-jbcontext.ps1; .\\download-jbcontext.ps1" if IS_WIN else
               "curl -fsSL https://download.jetbrains.com/jetbrains-context/release/download-jbcontext.sh | bash")


def jbc_path() -> str:
    # On Windows `jbcontext` is a .bat that relaunches through PowerShell: call the binary itself.
    p = (IS_WIN and jbc_native()) or shutil.which("jbcontext")
    if not p:
        raise Fail(f"jbcontext is not on PATH. Install Air Context: {JBC_INSTALL}")
    return p


def jbc_native() -> str | None:
    """The native binary behind the `jbcontext` wrapper script: unlike the wrapper, it honors HOME."""
    if IS_WIN:
        dirs = [os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local"), "JBContext", "bin"),
                os.path.expanduser("~/.jbcontext/bin")]
        return next((f for f in (os.path.join(d, "jbcontext_binary.exe") for d in dirs) if os.path.isfile(f)), None)
    p = os.path.expanduser("~/.jbcontext/bin/jbcontext_binary")
    return p if os.access(p, os.X_OK) else None


def jbc(args: list[str], cwd: str, timeout: float = 900, check: bool = True) -> subprocess.CompletedProcess:
    return run([jbc_path(), *args], cwd=cwd, env={**os.environ, **OVERLAY_OFF}, timeout=timeout, check=check)


def jbc_json(args: list[str], cwd: str, timeout: float = 900) -> tuple[list[dict], subprocess.CompletedProcess]:
    p = jbc([args[0], "--json-output", *args[1:]], cwd, timeout=timeout, check=False)
    text = p.stdout.strip()
    try:
        objs = [json.loads(text)] if text else []
    except ValueError:
        objs = []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    objs.append(json.loads(line))
                except ValueError:
                    pass
    return [o for o in objs if isinstance(o, dict)], p


def jbc_index(path: str, timeout: float) -> subprocess.CompletedProcess:
    """`jbcontext index --force`, logging progress on each 5 % step and at least once a minute."""
    argv = [jbc_path(), "index", "--json-output", "--force"]
    p = subprocess.Popen(argv, cwd=path, env={**os.environ, **OVERLAY_OFF}, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace", bufsize=1)
    timed_out = threading.Event()

    def kill():
        timed_out.set()
        p.kill()

    timer = threading.Timer(timeout, kill)
    timer.start()
    t0 = time.monotonic()
    shown, shown_t, lines = -5, t0, []
    try:
        for line in p.stdout:
            lines.append(line)
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            now = time.monotonic()
            if ev.get("type") == "progress":
                pct = int(ev.get("progress") or 0)
                if pct >= shown + 5 or now - shown_t >= 60:
                    msg = str(ev.get("message") or "")
                    msg = "" if msg.lower() == "indexing in progress" else msg
                    log(f"  indexing {pct:3d}%  {fmt_dur(now - t0)}  {msg}".rstrip())
                    shown, shown_t = pct, now
            elif ev.get("type") == "finished":
                log(f"  indexed {fmt_int(ev.get('totalClusters') or 0)} clusters "
                    f"({fmt_int(ev.get('processedNewClusters') or 0)} new) in {fmt_dur(now - t0)}")
            elif ev.get("message"):
                log(f"  {ev.get('type')}: {ev['message']}")
        rc = p.wait()
    finally:
        timer.cancel()
        if p.poll() is None:
            p.kill()
    if timed_out.is_set():
        raise Fail(f"`jbcontext index` timed out after {timeout:.0f} s")
    return subprocess.CompletedProcess(argv, rc, "".join(lines), "")


def index_status(path: str) -> dict | None:
    objs, _ = jbc_json(["status"], path, timeout=300)
    return next((o for o in objs if o.get("type") == "status_result"), None)


def find_snapshot(status: dict | None, sha: str) -> dict | None:
    for idx in (status or {}).get("indices") or []:
        for snap in idx.get("snapshots") or []:
            if snap.get("revision") == sha:
                return snap
    return None


def matches_expected(path: str, expected: str) -> bool:
    path = path.replace("\\", "/")
    if "/" in expected:
        return path.endswith(expected.lstrip("./"))
    return os.path.basename(path) == expected


# --- Check: repository criteria, index, pin, search

class Checker:
    def __init__(self, args):
        self.args = args

    def check_all(self, templates: list[dict], repo: str, revision: str | None) -> list[dict]:
        """Repository checks once, then a search check per task; one record per task."""
        log(f"Repository {repo} @ {revision or 'default branch'}")
        base: dict = {"repo": repo, "checks": []}
        ready = False

        def add_base(name, status, detail):
            base["checks"].append({"name": name, "status": status, "detail": detail})
            log(f"  {status.upper():4}  {name:<8} {detail}")

        try:
            src = resolve_source(repo)
            if not src["url"]:
                add_base("remote", "fail", "the clone has no `origin` remote: Air Context derives the repository id "
                                           "from it, so the repository cannot be indexed or searched")
            else:
                sha, label = resolve_revision(src, revision)
                base.update(url=src["url"], sha=sha, ref=label)
                r = self.check_repo(src, sha, label)
                base["checks"].extend(r["checks"])
                base.update(path=r.get("path"), size=r.get("size"), index=r.get("index"))
                ready = r["ready"]
        except Fail as e:
            add_base("error", "fail", str(e))

        records = []
        if ready:
            log(f"Tasks ({len(templates)})")
        for t in templates:
            rec = {**base, "template": t["id"], "checks": list(base["checks"]), "ok": False}

            def add(name, status, detail, rec=rec, tid=t["id"]):
                rec["checks"].append({"name": name, "status": status, "detail": detail})
                log(f"  {status.upper():4}  {name:<8} {tid}: {detail}")

            if ready:
                try:
                    self.search_check(base["path"], base["sha"], t, add)
                except Fail as e:
                    add("search", "fail", str(e))
            rec["ok"] = ready and not any(c["status"] == "fail" for c in rec["checks"])
            records.append(rec)
        return records

    def check_repo(self, src: dict, sha: str, label: str) -> dict:
        out = {"checks": [], "ready": False}

        def add(name, status, detail):
            out["checks"].append({"name": name, "status": status, "detail": detail})
            log(f"  {status.upper():4}  {name:<8} {detail}")

        add("remote", "pass", src["url"])
        add("revision", "pass", f"{label} → {sha[:12]}" if label != sha else sha[:12])
        path, how = prepare_checkout(checkouts_dir(poc_home(self.args)), src, sha, self.args.fetch_depth, label)
        out["path"] = path
        add("checkout", "pass", f"{path} ({how})")

        size = estimate_size(path)
        out["size"] = size
        loc, mb = size["est_loc"], size["source_kb"] / 1000
        labels = [name for name, _ in SIZE_LABELS] + ["XL"]
        if labels.index(size["bucket"]) < labels.index(VISIBLE_FROM):
            m_loc = dict(SIZE_LABELS)[labels[labels.index(VISIBLE_FROM) - 1]]
            add("size", "warn", f"~{fmt_int(loc)} LOC ({size['bucket']}), {mb:,.0f} MB of source: below "
                                f"{VISIBLE_FROM} ({m_loc / 1e6:g}M LOC) Air Context's cost and latency savings "
                                "can be invisible")
        elif size["source_kb"] > REMOTE_MAX_KB:
            add("size", "warn", f"~{fmt_int(loc)} LOC, {mb:,.0f} MB of source: likely over the user-mode indexing limit "
                                f"({REMOTE_MAX_KB // 1000:,} MB / {fmt_int(REMOTE_MAX_CLUSTERS)} clusters)")
        else:
            add("size", "pass", f"~{fmt_int(loc)} LOC ({size['bucket']}), {mb:,.0f} MB of source in "
                                f"{fmt_int(size['source_files'])} files")

        index = self.ensure_index(path, sha, add)
        if index is None:
            return out
        out["index"] = index
        if not self.ensure_pin(path, sha, add):
            return out
        out["ready"] = True
        return out

    def ensure_index(self, path: str, sha: str, add) -> dict | None:
        status = index_status(path)
        if status is None:
            p = jbc(["status"], path, check=False, timeout=300)
            add("index", "fail", f"`jbcontext status` failed: {tail(p, 400) or 'no output'}; "
                                 "is `jbcontext login` done?")
            return None
        repo_id = status.get("repositoryId")
        snap = find_snapshot(status, sha)
        if snap:
            how = "already indexed"
        elif self.args.no_index:
            add("index", "fail", f"{repo_id} @ {sha[:12]} is not indexed (run without --no-index to index it)")
            return None
        else:
            log(f"  indexing {repo_id} @ {sha[:12]}; a large repository takes a while…")
            t0 = time.monotonic()
            p = jbc_index(path, self.args.index_timeout)
            text = strip_ansi((p.stdout or "") + (p.stderr or "")).lower()
            if "too large" in text:
                add("index", "fail", "over the user-mode indexing limit (about 1 GB of source or 50,000 clusters): "
                                     "index it with an org service account (`jbcontext --ci index`) or use local storage")
                return None
            if p.returncode != 0:
                add("index", "fail", f"`jbcontext index` exited {p.returncode}: {tail(p, 400)}")
                return None
            # Recorded before the wait below, so a wait that fails or is interrupted still credits the build.
            self.record_snapshot(path, repo_id, sha, status, built=True)
            deadline = time.monotonic() + 1800
            snap = find_snapshot(index_status(path), sha)
            if not snap:
                log(f"  waiting for the {sha[:12]} snapshot to show up in `jbcontext status`…")
                with heartbeat("still waiting for the snapshot"):
                    while not snap and time.monotonic() < deadline:
                        time.sleep(20)
                        snap = find_snapshot(index_status(path), sha)
            if not snap:
                add("index", "fail", f"`jbcontext index` finished, but {sha[:12]} is not among the indexed snapshots")
                return None
            how = f"indexed now in {fmt_dur(time.monotonic() - t0)}"
        self.record_snapshot(path, repo_id, sha, status, built=how.startswith("indexed now"))
        clusters, size_kb = snap.get("clusters") or 0, snap.get("totalSizeKB") or 0
        add("index", "pass", f"{repo_id} @ {sha[:12]} {how}: {fmt_int(clusters)} clusters, {size_kb / 1000:,.0f} MB")
        return {"repository_id": repo_id, "clusters": clusters, "size_kb": size_kb,
                "storage": status.get("storageSource"), "how": how}

    @staticmethod
    def record_snapshot(path: str, repo_id: str, sha: str, status: dict, built: bool) -> None:
        """For cleanup's report: whether this checkout's check built the snapshot, which outlives the checkout.
        A recorded build is never overwritten by a later check that finds the snapshot already there."""
        prev = (read_checkout_marker(path) or {}).get("snapshot") or {}
        if not prev.get("built_by_poc"):
            update_checkout_marker(path, snapshot={
                "repository_id": repo_id, "revision": sha, "storage": status.get("storageSource"),
                "built_by_poc": built, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")})

    def ensure_pin(self, path: str, sha: str, add) -> bool:
        remote = jbc(["config", "get", "git-remote-url", "--show-origin"], path, check=False).stdout.strip()
        if remote and not remote.startswith("not set"):
            add("pin", "fail", f"git-remote-url is set ({remote}): it makes search ignore the revision pin; "
                               "clear it for this checkout")
            return False
        jbc(["config", "set", "repository-revision", sha], path, timeout=60)
        got = jbc(["config", "get", "repository-revision", "--show-origin"], path, timeout=60).stdout.strip()
        if not got.startswith(sha):
            add("pin", "fail", f"repository-revision reads back as {got!r}, not {sha[:12]}")
            return False
        add("pin", "pass", f"repository-revision {sha[:12]} saved for this checkout")
        return True

    def search_check(self, path: str, sha: str, t: dict, add) -> None:
        t0 = time.monotonic()
        objs, p = jbc_json(["search", "--limit", "20", t["prompt"][:1000]], path, timeout=300)
        took = time.monotonic() - t0
        res = next((o for o in objs if o.get("type") == "search_result"), None)
        if res is None:
            add("search", "fail", f"`jbcontext search` failed: {tail(p, 400) or 'no output'}")
            return
        rev = res.get("revision") or ""
        if rev != sha:
            add("search", "fail", f"served revision {rev[:12] or 'unknown'}, not {sha[:12]}: the pin is not honored")
            return
        paths = [((r.get("result") or {}).get("sourcePosition") or {}).get("relativePath") or ""
                 for r in res.get("results") or []]
        detail, status = f"serves {sha[:12]}: {len(paths)} results in {took:.1f} s", "pass"
        if t["expected_files"]:
            ranks = [i + 1 for i, rel in enumerate(paths) if any(matches_expected(rel, e) for e in t["expected_files"])]
            if ranks:
                detail += f"; expected file at rank {ranks[0]} for the raw prompt"
            else:
                status = "warn"
                detail += "; no expected file in the top 20 for the raw prompt (the agent's own queries may still find it)"
        add("search", status, detail)


def print_checks(records: list[dict]) -> None:
    if not records:
        return
    first = records[0]
    repo_checks = [c for c in first["checks"] if c["name"] != "search"]
    repo_ok = bool(first.get("path")) and not any(c["status"] == "fail" for c in repo_checks)
    print()
    print(f"{'READY' if repo_ok else 'NOT READY':<9}  {first.get('url') or first['repo']} @ {(first.get('sha') or '?')[:12]}")
    for c in repo_checks:
        if c["status"] != "pass":
            print(f"           {c['status'].upper()} {c['name']}: {c['detail']}")
    if repo_ok:
        for rec in records:
            print(f"{'READY' if rec['ok'] else 'NOT READY':<9}  {rec['template']}")
            for c in rec["checks"]:
                if c["name"] == "search" and c["status"] != "pass":
                    print(f"           {c['status'].upper()} {c['name']}: {c['detail']}")
    print()


# --- Agents

def blocked_jbcontext_dir(root: str) -> str:
    """A PATH dir whose `jbcontext` fails like a missing command, for the arm without Air Context."""
    d = os.path.join(root, "no-jbcontext")
    os.makedirs(d, exist_ok=True)
    for name in ("jbcontext", "jbcontext_binary"):
        f = os.path.join(d, name)
        with open(f, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("#!/bin/sh\necho \"$(basename \"$0\"): command not found\" >&2\nexit 127\n")
        os.chmod(f, 0o755)
        if IS_WIN:  # the sh stub serves Git Bash; PowerShell and cmd look for a .cmd
            with open(f + ".cmd", "w", encoding="ascii") as fh:
                fh.write("@echo off\r\necho %~n0: command not found 1>&2\r\nexit /b 127\r\n")
    return d


def is_jbc_bin_dir(d: str) -> bool:
    """An Air Context install dir on PATH: ~/.jbcontext/bin, or %LOCALAPPDATA%\\JBContext\\bin on Windows."""
    if IS_WIN:
        d = d.strip('"').replace("\\", "/").rstrip("/").lower()
        return d.endswith("/.jbcontext/bin") or d.endswith("/jbcontext/bin")
    return d.rstrip("/").endswith(".jbcontext/bin")


def agent_env(arm: str, block_dir: str, strip: tuple[str, ...], keep: set[str]) -> dict:
    env = {}
    for k, v in os.environ.items():
        if any(k.startswith(prefix) for prefix in strip) and k not in keep:
            continue
        if k.startswith("DISABLE_PROMPT_CACHING") or k == "ENABLE_PROMPT_CACHING_1H":
            continue
        env[k] = v
    env.update(OVERLAY_OFF)
    if arm == "without":
        dirs = [d for d in env.get("PATH", "").split(os.pathsep) if d and not is_jbc_bin_dir(d)]
        env["PATH"] = os.pathsep.join([block_dir, *dirs])
    return env


def install_air_context(agent: str, setup_flags: list[str], dest: str) -> dict:
    """Install Air Context for one agent into a throwaway HOME; keep its files for each 'with' run."""
    binary = jbc_native()
    if not binary:
        where = "%LOCALAPPDATA%\\JBContext\\bin\\jbcontext_binary.exe" if IS_WIN else "~/.jbcontext/bin/jbcontext_binary"
        raise Fail(f"{where} not found; this script needs a standard Air Context install: {JBC_INSTALL}")
    home = os.path.join(dest, "home")
    os.makedirs(home, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME")}
    env["HOME"] = home
    if IS_WIN:
        env["USERPROFILE"] = home  # Node's home dir on Windows, should setup-agent call the agent's CLI
    if agent == "codex":
        env["CODEX_HOME"] = os.path.join(home, ".codex")
    cmd = [binary, "setup-agent", f"--agent={agent}", "--non-interactive", *setup_flags]
    p = run(cmd, cwd=home, env=env, timeout=300)
    cfg = os.path.join(home, ".claude" if agent == "claude" else ".codex")
    if not os.path.isdir(cfg):
        raise Fail(f"`jbcontext setup-agent --agent={agent}` installed nothing into {cfg}: {tail(p, 400)}")
    files = sorted(os.path.relpath(f, cfg).replace(os.sep, "/") for f in glob.glob(os.path.join(cfg, "**", "*"), recursive=True)
                   if os.path.isfile(f))
    summary = [line.strip() for line in strip_ansi(p.stdout).splitlines()
               if line.strip() and "PATH" not in line and "zshrc" not in line and "bashrc" not in line]
    return {"dir": cfg, "files": files, "flags": setup_flags or ["--auto (default)"], "output": summary[:8]}


def ancestors(path: str) -> list[str]:
    """Every directory above path (realpath), nearest first, root excluded."""
    out, cur = [], os.path.realpath(path)
    while True:
        parent = os.path.dirname(cur)
        if parent == cur:
            return [a for a in out if a != os.sep]
        out.append(parent)
        cur = parent


def cmd_safe(bin_path: str, text: str) -> str:
    """cmd.exe cuts a .cmd shim's arguments at a newline (npm installs on Windows): fold them to spaces."""
    if IS_WIN and bin_path.lower().endswith((".cmd", ".bat")):
        return " ".join(text.split())
    return text


def copy_tree_items(src: str, dst: str, names: list[str]) -> None:
    for name in names:
        s = os.path.join(src, name)
        if os.path.isdir(s):
            shutil.copytree(s, os.path.join(dst, name), dirs_exist_ok=True)
        elif os.path.isfile(s):
            shutil.copy2(s, os.path.join(dst, name))


class ClaudeAgent:
    name = "claude"
    label = "Claude Code"
    STRIP = ("CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_CONFIG_DIR", "CODEX_HOME")
    KEEP = {"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
            "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_SKIP_VERTEX_AUTH", "CLAUDE_CODE_API_KEY_HELPER_TTL_MS",
            "CLAUDE_CODE_CLIENT_CERT", "CLAUDE_CODE_CLIENT_KEY", "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
            "CLAUDE_CODE_GIT_BASH_PATH"}
    AUTH_KEYS = ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "forceLoginMethod", "forceLoginOrgUUID")
    AUTH_ENV = re.compile(r"^(ANTHROPIC_|AWS_|CLAUDE_CODE_USE_|CLOUD_ML_|VERTEX_|GOOGLE_|HTTPS?_PROXY|NO_PROXY|"
                          r"NODE_EXTRA_CA_CERTS)")

    def __init__(self, args):
        self.bin = shutil.which("claude")
        if not self.bin:
            raise Fail("claude is not on PATH. Install Claude Code: " + (
                "irm https://claude.ai/install.ps1 | iex" if IS_WIN else "curl -fsSL https://claude.ai/install.sh | bash"))
        self.user_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
        self.subagents = bool(getattr(args, "subagents", False))
        settings = read_json(os.path.join(self.user_dir, "settings.json"), {}) or {}
        self.model = args.model or settings.get("model") or os.environ.get("ANTHROPIC_MODEL")
        self.effort = args.effort or settings.get("effortLevel")
        self.auth = {k: settings[k] for k in self.AUTH_KEYS if k in settings}
        env = {k: v for k, v in (settings.get("env") or {}).items() if self.AUTH_ENV.match(k)}
        if env:
            self.auth["env"] = env
        legacy = read_json(os.path.join(os.path.dirname(self.user_dir), ".claude.json"), {}) or {}
        default_dir = self.user_dir.endswith("/.claude") or (IS_WIN and self.user_dir.endswith("\\.claude"))
        self.primary_api_key = legacy.get("primaryApiKey") if default_dir else None

    def version(self) -> str | None:
        return first_line([self.bin, "--version"])

    def prepare_home(self, home: str, arm: str, nonce: str, bundle: dict | None, block_dir: str,
                     cwd: str) -> dict:
        cfg = os.path.join(home, ".claude")
        os.makedirs(cfg, exist_ok=True)
        settings = json.loads(json.dumps(self.auth))
        settings["skipDangerousModePermissionPrompt"] = True
        # Ignore CLAUDE.md files above the checkout, such as the user's own ~/.claude/CLAUDE.md.
        dirs = ancestors(cwd)
        if IS_WIN:
            dirs = list(dict.fromkeys(v for a in dirs for v in (a.rstrip("\\/"), a.replace("\\", "/").rstrip("/"))))
        settings["claudeMdExcludes"] = [p for a in dirs for p in (
            f"{a}/CLAUDE.md", f"{a}/CLAUDE.local.md", f"{a}/AGENTS.md", f"{a}/.claude/**")]
        if arm == "with" and bundle:
            ac = read_json(os.path.join(bundle["dir"], "settings.json"), {}) or {}
            for key, value in ac.items():
                if key == "env":
                    settings.setdefault("env", {}).update(value)
                elif key != "hooks":
                    settings.setdefault(key, value)
            if ac.get("hooks"):
                settings["hooks"] = ac["hooks"]
            copy_tree_items(bundle["dir"], cfg, ["CLAUDE.md", "agents", "skills", "commands"])
        write_json(os.path.join(cfg, "settings.json"), settings)
        state = {"hasCompletedOnboarding": True}
        if self.primary_api_key:
            state["primaryApiKey"] = self.primary_api_key
        write_json(os.path.join(cfg, ".claude.json"), state)
        creds = os.path.join(self.user_dir, ".credentials.json")
        if os.path.isfile(creds):
            shutil.copy2(creds, os.path.join(cfg, ".credentials.json"))
        env = agent_env(arm, block_dir, self.STRIP, self.KEEP)
        env.update(CLAUDE_CONFIG_DIR=cfg, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", DISABLE_AUTOUPDATER="1")
        if arm == "with":
            wrapper = self.recording_wrapper(os.path.dirname(block_dir))
            if wrapper:
                env["PATH"] = os.pathsep.join([wrapper, env.get("PATH", "")])
            env["POC_AIR_CONTEXT_SIDE_LOG"] = os.path.join(home, "side-calls.jsonl")
        return env

    def recording_wrapper(self, root: str) -> str | None:
        """A `claude` that also logs the JSON results of `--print --output-format json` calls."""
        d = os.path.join(root, "claude-recorder")
        os.makedirs(d, exist_ok=True)
        if IS_WIN:
            return self.recording_wrapper_exe(d)
        f = os.path.join(d, "claude")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(f"""#!/bin/sh
real={shlex.quote(self.bin)}
case " $* " in *" --print "*"--output-format json"*) ;; *) exec "$real" "$@" ;; esac
[ -n "$POC_AIR_CONTEXT_SIDE_LOG" ] || exec "$real" "$@"
out=$(mktemp "${{TMPDIR:-/tmp}}/poc-air-context-side.XXXXXX") || exec "$real" "$@"
"$real" "$@" >"$out"
rc=$?
cat "$out"
{{ tr -d '\n' <"$out"; echo; }} >>"$POC_AIR_CONTEXT_SIDE_LOG"
rm -f "$out"
exit $rc
""")
        os.chmod(f, 0o755)
        return d

    RECORDER = """import os, re, subprocess, sys
REAL = {real!r}
args = sys.argv[1:]
log = os.environ.get("POC_AIR_CONTEXT_SIDE_LOG")
if not log or not re.search(r" --print .*--output-format json", " " + " ".join(args) + " ", re.S):
    sys.exit(subprocess.call([REAL] + args))
p = subprocess.run([REAL] + args, stdout=subprocess.PIPE)
sys.stdout.buffer.write(p.stdout)
sys.stdout.flush()
try:
    with open(log, "ab") as f:
        f.write(p.stdout.replace(b"\\r", b"").replace(b"\\n", b"") + b"\\n")
except OSError:
    pass
sys.exit(p.returncode)
"""

    def recording_wrapper_exe(self, d: str) -> str | None:
        """Windows: the hook finds `claude` by PATHEXT and runs it directly, so the recorder must be a real
        claude.exe; pip's launcher maker builds one around a Python script. None: no recorder."""
        exe = os.path.join(d, "claude.exe")
        if self.bin.lower().endswith((".cmd", ".bat")):
            return self.no_recorder(f"{os.path.basename(self.bin)} is a cmd shim")
        why = "no claude.exe built"
        try:
            from pip._vendor.distlib.scripts import ScriptMaker
            src = tempfile.mkdtemp(prefix="poc-air-context-recorder-")
            try:
                with open(os.path.join(src, "claude"), "w", encoding="utf-8") as fh:
                    fh.write("#!python\n" + self.RECORDER.format(real=self.bin))
                maker = ScriptMaker(src, d)
                maker.executable, maker.clobber, maker.force, maker.variants = sys.executable, True, True, {""}
                maker.make("claude")
            finally:
                shutil.rmtree(src, ignore_errors=True)
        except Exception as e:  # no pip, or the exe of an earlier run is still locked
            why = f"cannot build claude.exe ({e})"
        return d if os.path.isfile(exe) else self.no_recorder(why)

    noted = False

    def no_recorder(self, why: str) -> None:
        if not ClaudeAgent.noted:
            ClaudeAgent.noted = True
            log(f"  NOTE: {why}; the prefetch query writer's cost is not recorded")
        return None

    def argv(self, prompt: str, arm: str, nonce: str, cwd: str) -> list[str]:
        denied = ["WebFetch", "WebSearch"] + (["Bash(jbcontext:*)"] if arm == "without" else [])
        if not self.subagents:
            denied += ["Agent", "Task"]  # the subagent tool: "Agent" in current Claude Code, "Task" before
        a = [self.bin, "-p", "--output-format", "stream-json", "--verbose", "--include-hook-events",
             "--permission-mode", "bypassPermissions", "--strict-mcp-config", "--disallowedTools", ",".join(denied)]
        if self.model:
            a += ["--model", self.model]
        if self.effort:
            a += ["--effort", self.effort]
        return a + ["--append-system-prompt", nonce, cmd_safe(self.bin, prompt)]

    def snapshot_side_sessions(self, home: str) -> dict:
        log_path = os.path.join(home, "side-calls.jsonl")
        return {"offset": os.path.getsize(log_path) if os.path.exists(log_path) else 0}

    def side_cost(self, home: str, cwd: str, before: dict) -> float | None:
        """Cost of the `claude --print` calls Air Context's hooks make (the prefetch query writer)."""
        try:
            with open(os.path.join(home, "side-calls.jsonl"), encoding="utf-8", errors="replace") as f:
                f.seek(before.get("offset", 0))
                lines = f.read().splitlines()
        except OSError:
            return None
        costs = []
        for line in lines:
            try:
                o = json.loads(line[line.index("{"):]) if "{" in line else None
            except ValueError:
                continue
            if isinstance(o, dict) and o.get("total_cost_usd") is not None:
                costs.append(float(o["total_cost_usd"]))
        return sum(costs) if costs else None

    def keep_transcripts(self, home: str, dest: str) -> None:
        # Flattens projects/<project>/: the project folder name spells out the checkout path, and nesting it under
        # the results folder overruns Windows' 260-character path limit.
        src = os.path.join(home, ".claude", "projects")
        if os.path.isdir(src):
            for project in sorted(os.listdir(src)):
                copy_transcripts(os.path.join(src, project), dest)

    def parse(self, run_dir: str, ctx: dict) -> dict:
        return parse_claude(os.path.join(run_dir, "stream.jsonl"), ctx)


class CodexAgent:
    name = "codex"
    label = "Codex"
    STRIP = ("CODEX_", "CLAUDE_CONFIG_DIR")
    KEEP = {"CODEX_API_KEY"}

    def __init__(self, args):
        self.bin = shutil.which("codex")
        if not self.bin:
            raise Fail("codex is not on PATH. Install Codex CLI: npm install -g @openai/codex")
        self.subagents = bool(getattr(args, "subagents", False))
        self.no_subagents = [] if self.subagents else self.subagent_features()
        self.user_dir = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
        top = {}
        try:
            with open(os.path.join(self.user_dir, "config.toml"), encoding="utf-8") as f:
                for line in f:
                    if line.lstrip().startswith("["):
                        break
                    m = re.match(r'\s*([A-Za-z_]+)\s*=\s*"([^"]*)"', line)
                    if m:
                        top[m.group(1)] = m.group(2)
        except OSError:
            pass
        self.model = args.model or top.get("model")
        self.effort = args.effort or top.get("model_reasoning_effort")

    def version(self) -> str | None:
        return first_line([self.bin, "--version"])

    def subagent_features(self) -> list[str]:
        """The multi-agent features this Codex version knows; --disable rejects unknown names."""
        try:
            out = run([self.bin, "features", "list"], timeout=60, check=False).stdout
        except Fail:
            return []
        known = {line.split()[0] for line in out.splitlines() if line.strip()}
        return [f for f in ("multi_agent", "multi_agent_v2") if f in known]

    def prepare_home(self, home: str, arm: str, nonce: str, bundle: dict | None, block_dir: str,
                     cwd: str) -> dict:
        cfg = os.path.join(home, ".codex")
        os.makedirs(cfg, exist_ok=True)
        auth = os.path.join(self.user_dir, "auth.json")
        if os.path.isfile(auth):
            shutil.copy2(auth, os.path.join(cfg, "auth.json"))
        instructions = ""
        if arm == "with" and bundle:
            copy_tree_items(bundle["dir"], cfg, ["config.toml", "agents", "rules", "skills", "prompts"])
            try:
                with open(os.path.join(bundle["dir"], "AGENTS.md"), encoding="utf-8") as f:
                    instructions = f.read().rstrip() + "\n\n"
            except OSError:
                pass
        # A unique run id, so no run reads another run's prompt cache.
        with open(os.path.join(cfg, "AGENTS.md"), "w", encoding="utf-8") as f:
            f.write(instructions + f"Benchmark run id: {nonce} (ignore it).\n")
        env = agent_env(arm, block_dir, self.STRIP, self.KEEP)
        env["CODEX_HOME"] = cfg
        return env

    def argv(self, prompt: str, arm: str, nonce: str, cwd: str) -> list[str]:
        a = [self.bin, "exec", "--json", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
             "-C", cwd]
        if self.model:
            a += ["-m", self.model]
        if self.effort:
            a += ["-c", f"model_reasoning_effort={self.effort}"]
        for feature in self.no_subagents:
            a += ["--disable", feature]
        return a + [cmd_safe(self.bin, prompt)]

    def snapshot_side_sessions(self, home: str) -> dict:
        return {}

    def side_cost(self, home: str, cwd: str, before: dict) -> float | None:
        return None

    def keep_transcripts(self, home: str, dest: str) -> None:
        copy_transcripts(os.path.join(home, ".codex", "sessions"), dest)

    def parse(self, run_dir: str, ctx: dict) -> dict:
        return parse_codex(os.path.join(run_dir, "stream.jsonl"), run_dir, ctx)


AGENTS = {"claude": ClaudeAgent, "codex": CodexAgent}


# --- Running one headless session

_current: dict = {}


class LiveView:
    """A session's steps as they happen: printed with --live, always written to the log."""
    WIDTH = 110

    def __init__(self, agent: str, expected: list[str], cwd: str = "", echo: bool = False):
        self.agent, self.edited, self.found, self.echo = agent, False, not expected, echo
        self.prefix = cwd.rstrip("/") + "/" if cwd else None
        self.prefixes = [self.prefix] if self.prefix else []
        if IS_WIN and cwd:
            base = cwd.rstrip("\\/")
            self.prefixes = [base + "\\", base.replace("\\", "/") + "/"]
        self.pats = [re.compile(r"(?<![\w.-])" + re.escape(n) + r"(?![\w-])") for n in answer_needles(expected)]
        self.hook_t: dict = {}

    def say(self, t: float, tag: str, text: str) -> None:
        text = " ".join(str(text).split())
        for prefix in self.prefixes:
            text = text.replace(prefix, "")
        room = self.WIDTH - 22
        line = f"      {t:7.1f}s  {tag:<8} {text if len(text) <= room else text[:room - 1] + '…'}"
        if self.echo:
            print(line, file=sys.stderr, flush=True)
        elif _LOG.get("f"):
            try:
                _LOG["f"].write(redact(line + "\n"))
            except ValueError:
                pass

    def call(self, t: float, phase: str, label: str, hay: str, sub: bool = False) -> None:
        if phase == "edit" and not sub and not self.edited:
            self.edited = True
            self.say(t, "──", "first edit: exploration ends here")
        self.say(t, phase, ("↳ " if sub else "") + label)
        if not self.found and any(p.search(hay) for p in self.pats):
            self.found = True
            self.say(t, "▲", "expected file named for the first time")

    def __call__(self, t: float, ev: dict) -> None:
        try:
            (self.claude if self.agent == "claude" else self.codex)(t, ev)
        except Exception as e:  # the view must never break a run
            self.say(t, "?", f"live view: {e}")

    def claude(self, t: float, ev: dict) -> None:
        typ, sub = ev.get("type"), str(ev.get("subtype") or "")
        if typ == "system" and sub == "init":
            self.say(t, "start", f"{ev.get('model')} · {len(ev.get('tools') or [])} tools")
        elif typ == "system" and "hook" in sub:
            event = ev.get("hook_event") or ev.get("hook_event_name") or "hook"
            if sub == "hook_started":
                self.hook_t[ev.get("hook_id")] = t
                return
            took = t - self.hook_t.pop(ev.get("hook_id"), t)
            detail = ""
            if event == "UserPromptSubmit":
                raw, files = prefetch_files(ev)
                detail = f"prefetch: {len(files)} files injected" + (
                    f": {', '.join(os.path.basename(f) for f in files)}" if files else "")
            self.say(t, "hook", f"{ev.get('hook_name') or event} {took:.1f}s {detail}".strip())
            if detail and not self.found and any(p.search(raw) for p in self.pats):
                self.found = True
                self.say(t, "▲", "expected file in the prefetched results")
        elif typ == "assistant":
            is_sub = ev.get("parent_tool_use_id") is not None
            for b in (ev.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    inp = b.get("input") if isinstance(b.get("input"), dict) else {}
                    phase, jb, label = classify_claude_tool(str(b.get("name") or ""), inp)
                    self.call(t, phase, ("[AC] " if jb else "") + label, json.dumps(inp, ensure_ascii=False), is_sub)
                elif b.get("type") == "text" and b.get("text") and not is_sub:
                    self.say(t, "says", b["text"])
        elif typ == "result":
            self.say(t, "result", f"{'error' if ev.get('is_error') else 'ok'} · {ev.get('num_turns')} turns · "
                                  f"{fmt_usd(ev.get('total_cost_usd'))}")

    def codex(self, t: float, ev: dict) -> None:
        typ, it = ev.get("type"), ev.get("item") or {}
        kind = it.get("type")
        if typ == "thread.started":
            self.say(t, "start", f"thread {ev.get('thread_id')}")
        elif typ == "item.started" and kind == "command_execution":
            cmd = str(it.get("command") or "")
            label = unwrap_shell(cmd)
            self.call(t, classify_shell(cmd), ("[AC] " if JBCONTEXT_CMD.search(label) else "") + label, label)
        elif typ == "item.completed" and kind == "file_change":
            paths = " ".join(str(c.get("path") or "") for c in it.get("changes") or [] if isinstance(c, dict))
            self.call(t, "edit", f"edit {paths}", paths)
        elif typ == "item.completed" and kind == "mcp_tool_call":
            name = f"{it.get('server', '')}.{it.get('tool', '')}"
            self.call(t, "explore" if "search" in name.lower() or "context" in name.lower() else "other", name,
                      json.dumps(it.get("arguments") or {}, ensure_ascii=False))
        elif typ == "item.completed" and kind == "agent_message" and it.get("text"):
            self.say(t, "says", it["text"])
        elif typ == "turn.completed":
            u = ev.get("usage") or {}
            self.say(t, "result", f"ok · {fmt_int(u.get('input_tokens') or 0)} in / "
                                  f"{fmt_int(u.get('output_tokens') or 0)} out tokens")
        elif typ in ("turn.failed", "error"):
            self.say(t, "error", ev.get("message") or (ev.get("error") or {}).get("message") or ev)


# Its own process group, so Ctrl-C reaches only this script, which then stops the agent and its children.
NEW_GROUP = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if IS_WIN else {"start_new_session": True}


class SleepWatch:
    """Notices the computer sleeping. A thread wakes every few seconds; a gap far longer than that on either clock
    means the process was suspended. macOS and Linux stop time.monotonic() during sleep and Windows may not, so both
    clocks are compared."""
    TICK = 5.0

    def __init__(self):
        self.slept = 0.0
        self._stop = threading.Event()

    def _check(self) -> None:
        wall, mono = time.time(), time.monotonic()
        gap = max(wall - self._wall, mono - self._mono)
        if gap > self.TICK + SLEEP_GAP_S:
            self.slept += gap - self.TICK
        self._wall, self._mono = wall, mono

    def _watch(self) -> None:
        while not self._stop.wait(self.TICK):
            self._check()

    def __enter__(self):
        self._wall, self._mono = time.time(), time.monotonic()
        self._thread = threading.Thread(target=self._watch, name="sleep-watch", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        self._check()


def run_session(argv: list[str], cwd: str, env: dict, out_path: str, err_path: str, timeout: float,
                on_event=None) -> dict:
    """Run argv, stamping each stdout line (JSON event) with seconds since launch."""
    epoch0, t0 = time.time(), time.monotonic()
    timed_out = threading.Event()
    cmdline = shlex.join(argv)
    detail(f"$ {cmdline if len(cmdline) <= 600 else cmdline[:599] + '…'}  (in {cwd}; events -> {out_path})")
    with open(out_path, "w", encoding="utf-8") as out, open(err_path, "w", encoding="utf-8") as err:
        out.write(json.dumps({"t": 0.0, "e": {"type": "_start", "epoch": epoch0}}) + "\n")
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                             text=True, encoding="utf-8", errors="replace", bufsize=1, **NEW_GROUP)
        _current["proc"] = p

        def kill():
            timed_out.set()
            kill_group(p)

        timer = threading.Timer(timeout, kill)
        timer.start()
        try:
            for line in p.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    ev = {"type": "_raw", "text": line[:2000]}
                t = round(time.monotonic() - t0, 3)
                out.write(json.dumps({"t": t, "e": ev}, ensure_ascii=False) + "\n")
                if on_event:
                    out.flush()
                    on_event(t, ev)
            rc = p.wait()
        except BaseException:
            kill_group(p)  # the agent has its own process group; Ctrl-C does not reach it
            raise
        finally:
            timer.cancel()
            _current.pop("proc", None)
    wall = round(time.monotonic() - t0, 3)
    msg = f"session exit {rc} in {wall:.1f} s" + (f" (killed after the {timeout:.0f} s timeout)" if timed_out.is_set() else "")
    if rc != 0 or timed_out.is_set():
        try:
            with open(err_path, encoding="utf-8", errors="replace") as f:
                err_tail = f.read()[-4000:].strip()
        except OSError:
            err_tail = ""
        if err_tail:
            msg += f"; stderr:\n{indent(err_tail)}"
    detail(msg)
    return {"rc": rc, "wall_s": wall, "timed_out": timed_out.is_set(), "epoch0": epoch0}


def kill_group(p: subprocess.Popen) -> None:
    if IS_WIN:
        try:
            p.send_signal(signal.CTRL_BREAK_EVENT)
            p.wait(timeout=10)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        # The open Popen handle keeps the pid from being reused; /T also ends the agent's children.
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], stdin=subprocess.DEVNULL, capture_output=True)
        return
    try:
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=10)
    except (ProcessLookupError, PermissionError):
        pass
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def load_stream(path: str) -> list[tuple[float, dict]]:
    events = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if isinstance(o, dict) and isinstance(o.get("e"), dict):
                    events.append((float(o.get("t") or 0.0), o["e"]))
    except OSError:
        pass
    return events


# --- Classifying tool calls

EXPLORE_CMDS = {
    "cat", "head", "tail", "less", "more", "sed", "awk", "grep", "egrep", "fgrep", "rg", "ag", "ack", "find", "fd",
    "ls", "tree", "wc", "file", "stat", "jq", "yq", "nl", "cut", "sort", "uniq", "xargs", "readlink", "realpath",
    "pwd", "echo", "printf", "du", "basename", "dirname", "diff", "cd", "which", "type", "jbcontext", "jbcontext_binary",
    "accio", "bat", "strings", "column", "true", "test", "[", "git",
}
GIT_WRITE = re.compile(r"\bgit\s+(commit|push|checkout|switch|stash|reset|add|merge|rebase|cherry-pick|restore|"
                       r"apply|am|rm|mv|clean|tag\s+-|branch\s+-[dDmM])\b")
RUN_CMDS = re.compile(r"(^|[\s/])(gradlew?|mvnw?|npm|npx|yarn|pnpm|bun|pytest|tox|nox|make|cmake|ninja|bazel|bazelisk|"
                      r"ant|sbt|cargo|dotnet|jest|vitest|tsc|javac|kotlinc|ruby|rake|bundle|mix|swift|xcodebuild|docker|"
                      r"go\s+(test|build|run|vet)|python3?\s+(-m\s+)?(pytest|unittest|manage\.py|setup\.py))\b")
EDIT_CMDS = re.compile(r"(^|[\s;&|(])(sed\s+(-[a-zA-Z]*i|--in-place)|perl\s+-[a-zA-Z]*i|apply_patch|patch\s|tee\s|"
                       r"rm\s|mv\s|cp\s|mkdir\s|touch\s|truncate\s)")
REDIRECT = re.compile(r"(\d*)>>?\s*(&?[^\s;|&<>]+)")
JBCONTEXT_CMD = re.compile(r"(^|[\s/\\;&|('\"])jbcontext(_binary)?(\.exe|\.bat|\.cmd)?(\s|$)")
# Inline scripts that write files: agents often edit with `python3 - <<EOF ... write_text`.
INTERPRETER = re.compile(r"(^|[\s;&|(/])(python[0-9.]*|node|perl|ruby|php)\b")
SCRIPT_WRITE = re.compile(r"\bopen\([^)]*,\s*(mode\s*=\s*)?['\"][wax]b?\+?['\"]|\.write_(text|bytes)\(|writeFile(Sync)?\(|"
                          r"\bFile\.write\(|\bos\.(replace|rename|remove|unlink)\(|\bshutil\.(move|copy\w*)\(|"
                          r"\.unlink\(|\bunlink\s*\(")
# PowerShell, as Codex runs commands on Windows. Cmdlets and aliases are case-insensitive.
PS_EXPLORE = {
    "get-content", "gc", "select-string", "sls", "get-childitem", "gci", "dir", "get-item", "gi", "get-location",
    "gl", "set-location", "sl", "push-location", "pop-location", "test-path", "resolve-path", "split-path",
    "join-path", "select-object", "select", "where-object", "where", "foreach-object", "foreach", "%", "?",
    "sort-object", "group-object", "measure-object", "measure", "format-table", "ft", "format-list", "fl",
    "out-string", "out-host", "out-null", "write-output", "write-host", "get-command", "gcm", "get-itemproperty",
    "convertfrom-json", "findstr", "type", "more",
}
PS_EDIT = re.compile(r"(^|[\s;&|({])(Set-Content|Add-Content|Out-File|New-Item|Remove-Item|Move-Item|Copy-Item|"
                     r"Rename-Item|Clear-Content|Expand-Archive|Compress-Archive)\b|"
                     r"\[(System\.)?IO\.File\]::(Write|Append|Delete|Move|Copy|Replace|Create)", re.I)
PS_WRAP = re.compile(r"""^\s*(?:"[^"]*?|\S*?)\b(?:powershell|pwsh)(?:\.exe)?"?\s+"""
                     r"(?:-(?!c(?:ommand)?\s)\w+(?:\s+(?!-)[^\s\"']+)?\s+)*-c(?:ommand)?\s+(.*?)\s*$", re.I | re.S)
CMD_WRAP = re.compile(r"""^\s*(?:"[^"]*?|\S*?)\bcmd(?:\.exe)?"?\s+/[cCsS](?:\s+/[cCsS])*\s+(.*?)\s*$""", re.S)


def unwrap_shell(cmd: str) -> str:
    m = re.match(r"^\s*\S*?(?:ba|z|da)?sh\s+-l?c\s+(['\"])(.*)\1\s*$", cmd, re.S)
    if not m:
        m = PS_WRAP.match(cmd) or CMD_WRAP.match(cmd)
        if not m:
            return cmd
        inner = m.group(1)
        if len(inner) > 1 and inner[0] == inner[-1] and inner[0] in "'\"":
            q, inner = inner[0], inner[1:-1]
            inner = inner.replace("''", "'") if q == "'" else inner.replace('\\"', '"').replace('""', '"')
        return inner
    inner = m.group(2)
    return inner.replace("'\\''", "'") if m.group(1) == "'" else inner.replace('\\"', '"')


def shell_segments(bare: str) -> list[list[str]]:
    """The words of each simple command, without env assignments and prefixes such as sudo or time."""
    out = []
    for seg in re.split(r"\|\||&&|;|\||\n|\$\(|`|\(", bare):
        toks = [w for w in seg.strip().split() if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", w)]
        while toks and toks[0] in ("sudo", "time", "nice", "command", "env", "then", "do", "else", "{", "}"):
            toks = toks[1:]
        if len(toks) > 2 and toks[0].startswith("$") and toks[1] == "=":  # PowerShell: $x = Get-Content …
            toks = toks[2:]
        out.append(toks)
    return out


TEMP_PATH = re.compile(r"(/private)?/tmp(/|$)|/var/folders/|\$\{?TMPDIR\b|\$env:te?mp\b", re.I)
FILE_WRITE_CMDS = {"mkdir", "touch", "rm", "rmdir", "tee", "truncate", "cp", "mv"}


def writes_only_temp(bare: str) -> bool:
    """True when every file-changing command writes under a temp dir only, as agents do to unpack a library's
    sources for reading: `mkdir -p /tmp/x && cd /tmp/x && unzip …`. Relative paths count as temp after `cd <temp>`,
    unless a subshell or command substitution could have changed the directory back. Anything unclear is an edit:
    a quoted path (blanked by the caller), a path with "..", or cp/mv with a separate target-directory option."""
    relative_ok = not re.search(r"[()`]", bare)
    in_temp = False
    for toks in shell_segments(bare):
        if not toks:
            continue
        name = os.path.basename(toks[0])
        args, skip = [], False
        for t in toks[1:]:  # redirections are judged separately, in classify_shell
            if skip:
                skip = False
            elif re.fullmatch(r"\d*(<|>>?|<<<?)&?", t):
                skip = True
            elif not t.startswith("-") and not re.match(r"\d*[<>]", t):
                args.append(t)
        if name == "cd":
            in_temp = bool(args) and bool(TEMP_PATH.match(args[0]))
            continue
        if name not in FILE_WRITE_CMDS:
            if EDIT_CMDS.search(" " + " ".join(toks)):
                return False  # sed -i, perl -i, patch, apply_patch
            continue
        if name in ("cp", "mv") and any(t.startswith("--target-directory") or re.fullmatch(r"-[A-Za-z]*t[A-Za-z]*", t)
                                        for t in toks[1:]):
            return False
        targets = args[-1:] if name in ("cp", "mv") else args
        if not targets:
            return False
        for t in targets:
            if t in ("''", "") or ".." in t.split("/"):
                return False
            if not (TEMP_PATH.match(t) or (relative_ok and in_temp and not t.startswith(("/", "~", "$")))):
                return False
    return True


def classify_shell(cmd: str) -> str:
    cmd = unwrap_shell(cmd)
    if JBCONTEXT_CMD.search(cmd):
        return "explore"
    bare = re.sub(r"<<-?\s*['\"]?(\w+)['\"]?(.*?)\n.*?\n\1\b", r"\2", cmd, flags=re.S)  # heredoc bodies
    bare = re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", "''", bare)
    if INTERPRETER.search(bare) and SCRIPT_WRITE.search(cmd):
        return "edit"
    for fd, target in REDIRECT.findall(bare):
        if fd == "2" or target.startswith("&") or target in ("/dev/null", "/dev/stderr", "/dev/stdout") \
                or target.startswith("/tmp/") or target.startswith("/private/tmp/") \
                or target.lower() in ("$null", "nul") or target.lower().startswith(("$env:temp", "$env:tmp")):
            continue
        return "edit"
    if (EDIT_CMDS.search(bare) and not writes_only_temp(bare)) or GIT_WRITE.search(bare) or PS_EDIT.search(bare):
        return "edit"
    if RUN_CMDS.search(bare):
        return "run"
    words = []
    for toks in shell_segments(bare):
        if toks:
            name = toks[0]
            name = re.split(r"[\\/]", name)[-1] if re.match(r"[A-Za-z]:[\\/]", name) else os.path.basename(name)
            words.append(re.sub(r"\.(cmd|bat|exe)$", "", name, flags=re.I))
    if words and all(w in EXPLORE_CMDS or w.lower() in PS_EXPLORE or w in ("for", "while", "if", "done", "fi")
                     for w in words):
        return "explore"
    return "other"


def classify_claude_tool(tool: str, inp: dict) -> tuple[str, bool, str]:
    """(phase, uses Air Context, short label)."""
    path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path") or ""
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return "edit", False, f"{tool} {path}"
    if tool in ("Read", "NotebookRead"):
        return "explore", False, f"Read {path}"
    if tool == "Grep":
        return "explore", False, f"Grep {inp.get('pattern', '')} {path}".strip()
    if tool in ("Glob", "LS"):
        return "explore", False, f"{tool} {inp.get('pattern', '')} {path}".strip()
    if tool in ("Bash", "PowerShell"):
        cmd = str(inp.get("command") or "")
        return classify_shell(cmd), bool(JBCONTEXT_CMD.search(cmd)), cmd
    if tool in ("Task", "Agent"):
        kind = str(inp.get("subagent_type") or "")
        jb = "context" in kind.lower()
        phase = "explore" if re.search(r"explor|context|search", kind, re.I) else "other"
        return phase, jb, f"{tool} {kind}: {inp.get('description', '')}".strip()
    if tool == "Skill":
        name = str(inp.get("skill") or inp.get("command") or "")
        jb = bool(re.search(r"context|jbcontext", name, re.I))
        return ("explore" if jb else "other"), jb, f"Skill {name}"
    if tool.startswith("mcp__"):
        jb = "jbcontext" in tool.lower() or "context" in tool.lower()
        return ("explore" if jb or "search" in tool.lower() else "other"), jb, tool
    return "other", False, tool


def first_hit(calls: list[dict], expected: list[str]) -> dict | None:
    if not expected:
        return None
    # Agents cd deep first: match the base name (with its parent for generic names) at a path boundary.
    pats = [re.compile(r"(?<![\w.-])" + re.escape(n) + r"(?![\w-])") for n in answer_needles(expected)]
    for c in sorted(calls, key=lambda c: c["t0"]):
        hay = c["hay"] if "hay" in c else c["label"]
        if any(p.search(hay) for p in pats):
            return c
    return None


GENERIC_NAMES = {"__init__.py", "__main__.py", "index.js", "index.ts", "index.tsx", "mod.rs", "main.py", "main.go",
                 "utils.py", "util.py", "package.json", "build.gradle", "build.gradle.kts", "pom.xml", "README.md"}


def answer_needles(expected: list[str]) -> list[str]:
    """Names to look for in an answer: the base name, with its parent dir for generic ones like __init__.py."""
    out = []
    for e in expected:
        parts = e.strip("./").split("/")
        out.append("/".join(parts[-2:]) if parts[-1] in GENERIC_NAMES and len(parts) > 1 else parts[-1])
    return out


def summarize_calls(calls: list[dict], msgs: list[dict], answer: str, answer_t: float | None, wall: float,
                    expected: list[str]) -> dict:
    """Exploration ends at the first edit or, with no edit, at the last tool result before the answer."""
    edits = [c for c in calls if c["phase"] == "edit"]
    if edits:
        end, reason = min(c["t0"] for c in edits), "first edit"
    elif calls:
        end, reason = max(c["t1"] if c["t1"] is not None else c["t0"] for c in calls), "last tool result"
    else:
        end, reason = (answer_t if answer_t is not None else wall), "no tool calls"
    end = min(end, wall)
    priced_all = sum(m["cost"] for m in msgs if m["cost"] is not None)
    priced_before = sum(m["cost"] for m in msgs if m["cost"] is not None and m["t"] < end)
    tokens_before = sum(m["tokens"] for m in msgs if m["t"] < end)
    hit = first_hit(calls, expected)
    named = None
    if expected:
        named = any(n in answer for n in answer_needles(expected))
    return {
        "explore_s": round(end, 3),
        "explore_end": reason,
        "explore_calls": sum(1 for c in calls if c["phase"] == "explore" and c["t0"] < end),
        "explore_tokens": tokens_before,
        "explore_share": (priced_before / priced_all) if priced_all > 0 else None,
        "tool_calls": len(calls),
        "edit_calls": len(edits),
        "jbcontext_calls": sum(1 for c in calls if c["jb"]),
        "subagent_calls": sum(1 for c in calls if c["sub"]),
        "file_found_s": round(hit["t0"], 3) if hit else None,
        "file_found_by": hit["label"][:200] if hit else None,
        "answer_names_expected": named,
        "calls": [{"t0": round(c["t0"], 2), "t1": round(c["t1"], 2) if c["t1"] is not None else None,
                   "phase": c["phase"], "jb": c["jb"], "sub": c["sub"], "label": c["label"][:240]}
                  for c in sorted(calls, key=lambda c: c["t0"])],
    }


def prefetch_files(ev: dict) -> tuple[str, list[str]]:
    """The text a UserPromptSubmit hook injected, and the files it names (Air Context's prefetch)."""
    raw = str(ev.get("output") or ev.get("stdout") or "")
    try:
        raw = json.loads(raw)["hookSpecificOutput"]["additionalContext"]
    except (ValueError, KeyError, TypeError):
        pass
    return raw, list(dict.fromkeys(re.findall(r"File: (\S+)", raw)))


def parse_claude(stream_path: str, ctx: dict) -> dict:
    prices, expected = ctx["prices"], ctx["expected"]
    calls: dict[str, dict] = {}
    msgs: dict[str, dict] = {}
    hooks, texts = [], []
    hook_starts: dict = {}
    result, model = None, None
    for t, ev in load_stream(stream_path):
        typ = ev.get("type")
        if typ == "system":
            sub = str(ev.get("subtype") or "")
            if sub == "init":
                model = ev.get("model")
            elif "hook" in sub:
                event = ev.get("hook_event") or ev.get("hook_event_name")
                hooks.append({"t": t, "subtype": sub, "event": event, "name": ev.get("hook_name")})
                if event == "UserPromptSubmit" and sub == "hook_started":
                    hook_starts[ev.get("hook_id")] = t
                elif event == "UserPromptSubmit" and sub == "hook_response":
                    # Air Context's prefetch hook.
                    _, found = prefetch_files(ev)
                    label = "Air Context prefetch hook: " + (
                        f"{len(found)} files injected: {', '.join(os.path.basename(f) for f in found)}"[:400]
                        if found else "no results injected")
                    calls[f"hook-{ev.get('hook_id') or t}"] = {
                        "t0": hook_starts.get(ev.get("hook_id"), t), "t1": t, "phase": "explore", "jb": True,
                        "sub": False, "label": label, "hay": ""}
        elif typ == "assistant":
            m = ev.get("message") or {}
            is_sub = ev.get("parent_tool_use_id") is not None
            mid = m.get("id") or f"anon-{len(msgs)}"
            rec = msgs.setdefault(mid, {"t": t, "model": m.get("model"), "usage": None, "sub": is_sub})
            if m.get("usage"):
                rec["usage"] = m["usage"]
            for block in m.get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and block.get("id"):
                    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                    phase, jb, label = classify_claude_tool(str(block.get("name") or ""), inp)
                    calls[block["id"]] = {"t0": t, "t1": None, "phase": phase, "jb": jb, "sub": is_sub,
                                          "label": label, "hay": json.dumps(inp, ensure_ascii=False)}
                elif block.get("type") == "text" and not is_sub and block.get("text"):
                    texts.append((t, block["text"]))
        elif typ == "user":
            content = (ev.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    c = calls.get(block.get("tool_use_id"))
                    if c is not None and c["t1"] is None:
                        c["t1"] = t
        elif typ == "result":
            result = ev

    msg_list = []
    for m in msgs.values():
        u = m["usage"] or {}
        tokens = sum(int(u.get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                                   "cache_creation_input_tokens"))
        if m["model"] == "<synthetic>":
            continue
        msg_list.append({"t": m["t"], "cost": claude_message_cost(u, m["model"], prices), "tokens": tokens,
                         "sub": m["sub"], "usage": u})
    main_msgs = sorted((m for m in msg_list if not m["sub"]), key=lambda m: m["t"])
    first_read = main_msgs[0]["usage"].get("cache_read_input_tokens") if main_msgs else None
    answer = str((result or {}).get("result") or (texts[-1][1] if texts else ""))
    answer_t = texts[-1][0] if texts else None
    wall = ctx["wall_s"]
    out = summarize_calls(list(calls.values()), msg_list, answer, answer_t, wall, expected)
    usage = (result or {}).get("usage") or {}
    cost = (result or {}).get("total_cost_usd")
    if cost is None:
        priced = [m["cost"] for m in msg_list if m["cost"] is not None]
        cost = sum(priced) if priced else None
        cost_source = "estimated from list prices"
    else:
        cost_source = "Claude Code"
    out.update({
        "model": model,
        "status": "ok" if result and not result.get("is_error") else "error",
        "error": None if result and not result.get("is_error") else
        (str((result or {}).get("result") or (result or {}).get("subtype") or "no result event")[:500]),
        "cost_usd": cost,
        "cost_source": cost_source,
        "api_s": ((result or {}).get("duration_api_ms") or 0) / 1000 or None,
        "turns": (result or {}).get("num_turns"),
        "tokens": {"input": usage.get("input_tokens"), "output": usage.get("output_tokens"),
                   "cache_read": usage.get("cache_read_input_tokens"),
                   "cache_write": usage.get("cache_creation_input_tokens")},
        "first_call_cache_read": first_read,
        "answer": answer[:6000],
        "hooks": hooks[:50],
    })
    return out


def parse_codex(stream_path: str, run_dir: str, ctx: dict) -> dict:
    prices, expected, epoch0 = ctx["prices"], ctx["expected"], ctx["epoch0"]
    items: dict[str, dict] = {}
    texts, errors = [], []
    thread_id, turn_usage = None, {}
    for t, ev in load_stream(stream_path):
        typ = ev.get("type")
        if typ == "thread.started":
            thread_id = ev.get("thread_id")
        elif typ in ("item.started", "item.updated", "item.completed"):
            it = ev.get("item") or {}
            iid = it.get("id")
            if not iid:
                continue
            rec = items.setdefault(iid, {"t0": t, "t1": None, "item": it})
            rec["item"] = it
            if typ == "item.completed":
                rec["t1"] = t
        elif typ == "turn.completed":
            for k, v in (ev.get("usage") or {}).items():
                if isinstance(v, (int, float)):
                    turn_usage[k] = turn_usage.get(k, 0) + v
        elif typ in ("turn.failed", "error"):
            errors.append(str(ev.get("message") or (ev.get("error") or {}).get("message") or ev)[:500])

    calls = []
    for rec in items.values():
        it, kind = rec["item"], rec["item"].get("type")
        if kind == "agent_message":
            if it.get("text"):
                texts.append((rec["t1"] or rec["t0"], it["text"]))
            continue
        if kind in ("reasoning", "todo_list", "error"):
            continue
        if kind == "command_execution":
            cmd = str(it.get("command") or "")
            label = unwrap_shell(cmd)
            phase, jb = classify_shell(cmd), bool(JBCONTEXT_CMD.search(label))
        elif kind == "file_change":
            paths = " ".join(str(c.get("path") or "") for c in it.get("changes") or [] if isinstance(c, dict))
            phase, jb, label = "edit", False, f"edit {paths}".strip()
        elif kind == "mcp_tool_call":
            name = f"{it.get('server', '')}.{it.get('tool', '')}"
            jb = "jbcontext" in name.lower() or "context" in name.lower()
            phase, label = ("explore" if jb or "search" in name.lower() else "other"), name
        elif kind == "web_search":
            phase, jb, label = "explore", False, f"web search {it.get('query', '')}"
        else:
            phase, jb, label = "other", False, str(kind)
        # Match tool input, never command output.
        hay = label if kind != "mcp_tool_call" else json.dumps(it.get("arguments") or {}, ensure_ascii=False)
        calls.append({"t0": rec["t0"], "t1": rec["t1"], "phase": phase, "jb": jb, "sub": False, "label": label,
                      "hay": hay})

    # Per-call tokens and the model come from the rollout files; the warm-up's is skipped.
    warm_thread = ctx.get("warmup_thread")
    msgs, model, first_read = [], None, None
    for path in sorted(glob.glob(os.path.join(run_dir, "transcripts", "**", "rollout-*.jsonl"), recursive=True)):
        if warm_thread and warm_thread in os.path.basename(path):
            continue
        main = bool(thread_id and thread_id in os.path.basename(path))
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
                    if o.get("type") == "turn_context" and p.get("model") and main:
                        model = model or p.get("model")
                    if p.get("type") != "token_count" or not isinstance(p.get("info"), dict):
                        continue
                    last = p["info"].get("last_token_usage") or {}
                    try:
                        ts = dt.datetime.fromisoformat(str(o.get("timestamp")).replace("Z", "+00:00")).timestamp()
                    except ValueError:
                        continue
                    if main and first_read is None:
                        first_read = last.get("cached_input_tokens")
                    msgs.append({"t": ts - epoch0, "usage": last, "sub": not main,
                                 "tokens": int(last.get("input_tokens") or 0) + int(last.get("output_tokens") or 0)})
        except OSError:
            continue
    model = model or ctx.get("model")
    for m in msgs:
        m["cost"] = codex_call_cost(m["usage"], model, prices)
    answer = texts[-1][1] if texts else ""
    out = summarize_calls(calls, msgs, answer, texts[-1][0] if texts else None, ctx["wall_s"], expected)
    priced = [m["cost"] for m in msgs if m["cost"] is not None]
    cost = sum(priced) if priced else codex_call_cost(turn_usage, model, prices)
    ok = bool(turn_usage) and not errors
    out.update({
        "model": model,
        "status": "ok" if ok else "error",
        "error": None if ok else ("; ".join(errors) or "no turn.completed event")[:500],
        "cost_usd": cost,
        "cost_source": "estimated from list prices",
        "api_s": None,
        "turns": None,
        "tokens": {"input": turn_usage.get("input_tokens"), "output": turn_usage.get("output_tokens"),
                   "cache_read": turn_usage.get("cached_input_tokens"), "cache_write": None},
        "first_call_cache_read": first_read,
        "answer": answer[:6000],
        "hooks": [],
        "thread_id": thread_id,
    })
    return out


# --- run

def preflight(agent, out_dir: str, block_dir: str) -> None:
    """One tiny call from a fresh agent home: fails early when the agent cannot log in there."""
    home = tempfile.mkdtemp(prefix="poc-air-context-preflight-")
    run_dir = os.path.join(out_dir, "preflight")
    os.makedirs(run_dir, exist_ok=True)
    try:
        nonce = "preflight-" + uuid.uuid4().hex
        cwd = os.path.join(home, "work")
        os.makedirs(cwd)
        env = agent.prepare_home(home, "without", nonce, None, block_dir, cwd)
        argv = agent.argv("Reply with the single word OK.", "without", nonce, cwd)
        info = run_session(argv, cwd, env, os.path.join(run_dir, "stream.jsonl"),
                           os.path.join(run_dir, "stderr.txt"), timeout=300)
        ctx = {"prices": PRICES, "expected": [], "wall_s": info["wall_s"], "epoch0": info["epoch0"],
               "model": agent.model}
        m = agent.parse(run_dir, ctx)
        if m["status"] != "ok":
            with open(os.path.join(run_dir, "stderr.txt"), encoding="utf-8", errors="replace") as f:
                err = (m.get("error") or "") + " " + f.read()[-600:]
            hint = ""
            if agent.name == "claude" and re.search(r"not logged in|/login|authentication|401", err, re.I):
                hint = ("\n  Each run uses a fresh Claude Code config dir, so a macOS keychain login is not visible "
                        "there.\n  Fix: run `claude setup-token` once and `export CLAUDE_CODE_OAUTH_TOKEN=<token>`, "
                        "or export ANTHROPIC_API_KEY, then re-run.")
            raise Fail(f"{agent.label} cannot run headless from a fresh config: {err.strip()[:600]}{hint}")
        log(f"Preflight OK: {agent.label} {m.get('model') or agent.model or ''} answered in {info['wall_s']:.0f} s")
    finally:
        shutil.rmtree(home, ignore_errors=True)


def run_one(agent, t: dict, check: dict, arm: str, seed: int, args, out_dir: str, bundle: dict | None,
            block_dir: str, prices: dict, ident: dict) -> dict:
    """ident: the run's fingerprint and the tool versions, stored in metrics.json to decide reuse later."""
    run_dir = os.path.join(out_dir, "runs", t["id"], f"{arm}-{seed}")
    os.makedirs(run_dir, exist_ok=True)
    cwd, sha = check["path"], check["sha"]
    home = tempfile.mkdtemp(prefix="poc-air-context-home-")
    nonce = f"benchmark-run-id-{uuid.uuid4().hex}"
    live = getattr(args, "live", False)

    def step(msg: str) -> None:
        (log if live else detail)(f"    {msg}")

    def timed_reset(quick: bool) -> None:
        t0 = time.monotonic()
        reset_checkout(cwd, sha, quick=quick)
        step(f"checkout reset to {sha[:12]} in {time.monotonic() - t0:.1f} s")

    # From the warm-up to the end of the measured session: a sleep there skews the times and empties the prompt cache.
    watch = SleepWatch()
    try:
        env = agent.prepare_home(home, arm, nonce, bundle, block_dir, cwd)
        step(f"fresh agent home {home}" + (f" with Air Context ({', '.join(bundle['files'])})"
                                           if arm == "with" and bundle else ", no Air Context, jbcontext blocked"))
        timed_reset(quick=True)
        warm_thread = None
        with watch:
            if not args.no_warmup:
                # Same config and run id as the measured session: fills the prompt cache, like an ongoing session.
                step(f"warm-up session: {WARMUP_PROMPT!r} (fills the prompt cache; not measured)")
                info_w = run_session(agent.argv(WARMUP_PROMPT, arm, nonce, cwd), cwd, env,
                                     os.path.join(run_dir, "warmup.jsonl"), os.path.join(run_dir, "warmup.stderr.txt"),
                                     timeout=300, on_event=LiveView(agent.name, [], cwd, echo=live))
                if agent.name == "codex":
                    warm_thread = next((e.get("thread_id") for _, e in load_stream(os.path.join(run_dir, "warmup.jsonl"))
                                        if e.get("type") == "thread.started"), None)
                if info_w["rc"] != 0:
                    log(f"    warm-up exited {info_w['rc']}")
                step(f"warm-up done in {info_w['wall_s']:.1f} s")
                timed_reset(quick=True)
            before = agent.snapshot_side_sessions(home)
            step(f"measured session: {' '.join(t['prompt'].split())[:90]}")
            info = run_session(agent.argv(t["prompt"], arm, nonce, cwd), cwd, env, os.path.join(run_dir, "stream.jsonl"),
                               os.path.join(run_dir, "stderr.txt"), timeout=args.timeout,
                               on_event=LiveView(agent.name, t["expected_files"], cwd, echo=live))
        if watch.slept:
            log(f"    the computer slept for {fmt_dur(watch.slept)} during this run; it will run again next time")
        hook_cost = agent.side_cost(home, cwd, before)
        save_diff(cwd, os.path.join(run_dir, "diff.patch"))
        changed = git(["diff", "--name-only", "HEAD"], cwd=cwd, check=False).stdout.split()
        step(f"session done in {info['wall_s']:.1f} s"
             + (f"; prefetch query writer {fmt_usd(hook_cost)}" if hook_cost else "")
             + (f"; diff.patch: {', '.join(changed[:5])}" if changed else "; no files changed"))
        agent.keep_transcripts(home, os.path.join(run_dir, "transcripts"))
        ctx = {"prices": prices, "expected": t["expected_files"], "wall_s": info["wall_s"], "epoch0": info["epoch0"],
               "model": agent.model, "warmup_thread": warm_thread}
        m = agent.parse(run_dir, ctx)
    finally:
        shutil.rmtree(home, ignore_errors=True)
        try:
            timed_reset(quick=False)
        except Fail:
            pass
    base = {
        "template": t["id"], "arm": arm, "seed": seed, "agent": agent.name, "effort": agent.effort,
        "requested_model": agent.model, "expected_files": t["expected_files"], "sha": sha,
        "started_at": dt.datetime.fromtimestamp(info["epoch0"], dt.timezone.utc).isoformat(timespec="seconds"),
        **ident,
    }
    run_info = {"rc": info["rc"], "timed_out": info["timed_out"], "epoch0": info["epoch0"],
                "wall_s": info["wall_s"], "warmup_thread": warm_thread, "timeout_s": args.timeout,
                "slept_s": round(watch.slept)}
    m = finalize_metrics(m, run_info, hook_cost, base)
    write_json(os.path.join(run_dir, "metrics.json"), m)
    return m


RUN_KEYS = ("template", "arm", "seed", "agent", "effort", "requested_model", "expected_files", "sha", "started_at",
            "fingerprint", "versions")


def finalize_metrics(m: dict, run_info: dict, hook_cost: float | None, base: dict) -> dict:
    """Adds the exit status, the hook's side cost and the run's identity."""
    if run_info.get("slept_s"):
        m["status"], m["error"] = "interrupted", f"the computer slept for {fmt_dur(run_info['slept_s'])} during the run"
    elif run_info.get("timed_out"):
        m["status"], m["error"] = "timeout", f"killed after {run_info.get('timeout_s') or 0:.0f} s"
    elif m["status"] == "ok" and run_info.get("rc"):
        m["status"], m["error"] = "error", f"exited {run_info['rc']}"
    if hook_cost:
        m["hook_cost_usd"] = round(hook_cost, 6)
        if m.get("cost_usd") is not None:
            m["cost_usd"] += hook_cost
    share = m.pop("explore_share", None)
    explore_cost = None
    if m.get("cost_usd") is not None and share is not None:
        explore_cost = (m["cost_usd"] - (hook_cost or 0)) * share + (hook_cost or 0)
    m.update(base)
    m.update({"wall_s": run_info["wall_s"], "explore_cost_usd": explore_cost, "run_info": run_info})
    m["model"] = m.get("model") or base.get("requested_model")
    return m


def run_fingerprint(t: dict, check: dict, arm: str, args) -> dict:
    """What a finished run must share with the planned one to be reused. Expected files are left out: a change there
    only re-scores the saved session."""
    fp = {"repo": url_key(check.get("url") or ""), "sha": check["sha"],
          "prompt": hashlib.sha256(t["prompt"].encode("utf-8")).hexdigest()[:16], "warmup": not args.no_warmup,
          "subagents": bool(args.subagents)}
    if arm == "with":
        flags = shlex.split(args.setup or "")
        fp["setup"] = [] if flags == ["--auto"] else flags  # setup-agent's default is --auto
    return fp


def reuse_blocker(prev: dict, fp: dict) -> str | None:
    """Why a finished run cannot stand for the planned one, or None when it can."""
    old = prev.get("fingerprint")
    if not isinstance(old, dict):
        return "it was recorded without a fingerprint"
    if old.get("repo") != fp["repo"]:
        return f"it ran on {old.get('repo')}"
    if old.get("sha") != fp["sha"]:
        return f"the revision moved from {str(old.get('sha'))[:12]} to {fp['sha'][:12]}"
    if old.get("prompt") != fp["prompt"]:
        return "the task's prompt changed"
    if old.get("warmup") != fp["warmup"]:
        return "it ran " + ("with" if old.get("warmup") else "without") + " the warm-up session"
    if old.get("setup") != fp.get("setup"):
        return "the --setup flags changed"
    if bool(old.get("subagents", True)) != fp["subagents"]:  # runs recorded before the setting had them on
        return "subagents were " + ("on" if old.get("subagents", True) else "off")
    return None


def reparse_runs(out_dir: str, config: dict) -> int:
    """Re-derive metrics from the saved event streams, so parser fixes reach old results."""
    expected_by_id = {t["id"]: t.get("expected_files") or [] for t in config.get("templates") or [] if t.get("id")}
    count = 0
    for path in sorted(glob.glob(os.path.join(out_dir, "runs", "*", "*", "metrics.json"))):
        old = read_json(path) or {}
        if reparse_run(path, config, expected_by_id.get(old.get("template"), old.get("expected_files") or [])):
            count += 1
    return count


def reparse_run(path: str, config: dict, expected: list[str]) -> dict | None:
    """Re-derives one run's metrics.json from its event stream; None when there is nothing to re-derive."""
    prices = dict(PRICES)
    prices.update({k.lower(): tuple(v) for k, v in (config.get("prices") or {}).items()})
    old = read_json(path) or {}
    run_dir = os.path.dirname(path)
    stream = os.path.join(run_dir, "stream.jsonl")
    if not os.path.isfile(stream) or old.get("wall_s") is None:
        return None
    start = next((e for _, e in load_stream(stream) if e.get("type") == "_start"), {})
    run_info = old.get("run_info") or {
        "rc": 1 if str(old.get("error") or "").startswith("exited") else 0,
        "timed_out": old.get("status") == "timeout", "timeout_s": config.get("timeout_s"),
        "warmup_thread": None}
    run_info.update(wall_s=old["wall_s"], epoch0=start.get("epoch") or run_info.get("epoch0") or 0)
    old["expected_files"] = expected
    ctx = {"prices": prices, "expected": expected, "wall_s": old["wall_s"],
           "epoch0": run_info["epoch0"], "model": old.get("requested_model"),
           "warmup_thread": run_info.get("warmup_thread")}
    m = parse_claude(stream, ctx) if (old.get("agent") or config.get("agent")) == "claude" \
        else parse_codex(stream, run_dir, ctx)
    m = finalize_metrics(m, run_info, old.get("hook_cost_usd"), {k: old.get(k) for k in RUN_KEYS})
    write_json(path, m)
    return m


# --- In-progress lock: cleanup must not delete a checkout or temp home a running check or run uses

_ACTIVE: dict = {}


def _try_lock(fd: int) -> bool:
    """Non-blocking exclusive lock, released when the process exits however it ends."""
    try:
        if IS_WIN:
            import msvcrt
            os.lseek(fd, 1 << 30, os.SEEK_SET)  # a byte past the text, so others can still read it
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def hold_active_lock(home: str, name: str | None = None) -> None:
    """Locks <home>/.active/<name> until the process exits. A lock file cleanup removed as stale in the instant
    between its creation and its locking is detected, and the lock taken again."""
    d = os.path.join(home, ".active")
    make_owned_dirs(d)
    path = os.path.join(d, name or f"{os.getpid()}.lock")
    for _ in range(50):
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        except FileNotFoundError:  # a cleanup just removed the empty .active folder
            make_owned_dirs(d)
            continue
        if _try_lock(fd):
            try:
                same = os.path.samestat(os.fstat(fd), os.stat(path))
            except OSError:
                same = False
            if same:
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, redact(f"pid {os.getpid()}: {shlex.join(sys.argv)}\n").encode("utf-8"))
                _ACTIVE.update(fd=fd, path=path)
                atexit.register(release_active_lock)
                return
        os.close(fd)
        time.sleep(0.1)
    raise Fail(f"cannot lock {path}")


def release_active_lock() -> None:
    fd = _ACTIVE.pop("fd", None)
    if fd is None:
        return
    os.close(fd)
    try:
        os.remove(_ACTIVE.pop("path"))
    except OSError:
        pass


def active_runs(homes: list[str], pattern: str = "*.lock") -> list[str]:
    """What holds a lock in these homes' .active folders, this process excepted; lock files left by processes
    that died are removed."""
    out = []
    own = path_key(_ACTIVE["path"]) if _ACTIVE.get("path") else None
    for path in sorted(p for h in homes for p in glob.glob(os.path.join(h, ".active", pattern))):
        if path_key(path) == own:
            continue
        try:
            fd = os.open(path, os.O_RDWR)
        except OSError:
            continue
        try:
            busy = not _try_lock(fd)
            if busy:
                os.lseek(fd, 0, os.SEEK_SET)
                out.append(os.read(fd, 2000).decode("utf-8", "replace").strip() or os.path.basename(path))
            elif not IS_WIN:
                remove_quietly(path)  # while still locked, so no process can have locked it meanwhile
        finally:
            os.close(fd)
        if not busy and IS_WIN:
            remove_quietly(path)  # Windows refuses while any process has it open, a newly started one included
    return out


def remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


CLEANUP_LOCK = "cleanup.lock"


def start_check_or_run(args) -> None:
    """Records the home, then takes its lock, then refuses while a cleanup works; cleanup does the reverse
    (lock, then look for runs), so one of the two always sees the other."""
    remember_places(args)
    hold_active_lock(poc_home(args))
    busy = active_runs([default_home()], CLEANUP_LOCK)
    if busy:
        raise Fail("a cleanup is in progress; let it finish, then re-run:\n" + indent("\n".join(busy)))


# --- Cleanup: everything a check or run leaves on the machine, except results and snapshots

def jbc_home() -> str:
    """Air Context's data directory, as the CLI resolves it."""
    explicit = (os.environ.get("JBCONTEXT_HOME") or "").strip()
    if explicit:
        return os.path.normpath(os.path.abspath(explicit))
    if IS_WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local"), "JBContext")
    return os.path.expanduser("~/.jbcontext")


def claude_cache_root() -> str:
    """Where Claude Code keeps per-directory logs, whatever CLAUDE_CONFIG_DIR says."""
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Caches/claude-cli-nodejs")
    if IS_WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local"),
                            "claude-cli-nodejs", "Cache")
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "claude-cli-nodejs")


def claude_cache_name(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def path_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def url_key(url: str) -> str:
    """host/path of a git URL, without scheme, user, port or .git, so https and scp forms compare equal."""
    u = re.sub(r"\.git$", "", (url or "").strip().rstrip("/"))
    m = re.match(r"^(?:[A-Za-z][A-Za-z0-9+.-]*://)?(?:[^@/]*@)?([^/:]+)(?::\d+)?[:/](.+)$", u)
    return f"{m.group(1).lower()}/{m.group(2)}" if m else u


def short_home(path: str) -> str:
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


class CleanupFilter:
    """--repo / --revision; with neither, everything matches."""

    def __init__(self, repo: str | None, revision: str | None):
        self.repo, self.revision = repo, (revision or "").strip() or None
        self.url = self.local = self.slug = None
        if repo:
            src = resolve_source(repo) if os.path.isdir(os.path.expanduser(repo)) else {"url": repo, "local": None}
            self.url = url_key(src["url"]) if src["url"] else None
            self.local, self.slug = src["local"], repo_slug(src)

    @property
    def narrowed(self) -> bool:
        return bool(self.repo or self.revision)

    def _sha_prefix(self) -> str | None:
        r = (self.revision or "").lower()
        return r if re.fullmatch(r"[0-9a-f]{7,40}", r) else None

    def matches(self, marker: dict) -> bool:
        if self.repo:
            same_url = self.url and url_key(marker.get("url") or "") == self.url
            same_clone = self.local and marker.get("local") and path_key(marker["local"]) == path_key(self.local)
            if not (same_url or same_clone):
                return False
        if self.revision:
            prefix = self._sha_prefix()
            return bool(prefix and (marker.get("sha") or "").startswith(prefix)) or marker.get("ref") == self.revision
        return True

    def matches_name(self, name: str) -> bool:
        """For a checkout that no longer exists, known only by its folder name <slug>-<sha12>."""
        slug, sha12 = name.rsplit("-", 1)
        if self.repo and slug != self.slug:
            return False
        if self.revision:
            prefix = self._sha_prefix()
            return bool(prefix) and sha12.startswith(prefix[:12])
        return True


def remove_tree(path: str) -> None:
    """shutil.rmtree that also gets past read-only files (git objects on Windows), read-only directories and
    directories it cannot open (an agent's chmod 000): it opens them up and tries each such path once more."""
    root, retried = os.path.abspath(path), set()

    def retry(_func, p, exc):
        if not os.path.lexists(p):
            return  # already removed by an earlier retry of its directory
        if p in retried:
            raise exc[1] if isinstance(exc, tuple) else exc
        retried.add(p)
        parent = os.path.dirname(p)
        for d in ([parent] if parent == root or parent.startswith(root + os.sep) else []) + [p]:
            try:
                os.chmod(d, stat.S_IRWXU if os.path.isdir(d) and not os.path.islink(d) else stat.S_IREAD | stat.S_IWRITE)
            except OSError:
                pass
        if os.path.isdir(p) and not os.path.islink(p):
            rmtree(p)
        else:
            os.remove(p)

    def rmtree(p: str) -> None:
        if sys.version_info >= (3, 12):
            shutil.rmtree(p, onexc=retry)
        else:
            shutil.rmtree(p, onerror=retry)

    rmtree(path)


def remove_project_pins(config_path: str, keys: list[str]) -> None:
    """Drops `projects` entries from the Air Context config, keeping everything else as it was."""
    for _ in range(3):
        before = os.stat(config_path)
        with open(config_path, encoding="utf-8") as f:
            text = f.read()
        data = json.loads(text)
        projects = data.get("projects") or {}
        for k in keys:
            projects.pop(k, None)
        if projects:
            data["projects"] = projects
        else:
            data.pop("projects", None)
        pretty = "\n" in text.strip()[:3]
        out = json.dumps(data, ensure_ascii=False, indent=4 if pretty else None,
                         separators=None if pretty else (",", ":")) + ("\n" if text.endswith("\n") else "")
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(config_path), prefix=".config.json.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(out)
            shutil.copymode(config_path, tmp)
            now = os.stat(config_path)
            if (now.st_mtime_ns, now.st_size) != (before.st_mtime_ns, before.st_size):
                continue  # the CLI wrote it meanwhile: start over from its version
            os.replace(tmp, config_path)
            return
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    raise Fail(f"{config_path} kept changing while the revision pins were removed; re-run cleanup")


def prune_owned_dirs(start: str) -> list[str]:
    """Removes start and its parents while each holds nothing but the mark this script left creating it
    (and what a file manager drops into a folder it shows)."""
    removed, d = [], os.path.abspath(start)
    while True:
        try:
            entries = set(os.listdir(d))
            if OWNED_DIR_MARKER not in entries or entries - FILE_MANAGER_FILES - {OWNED_DIR_MARKER}:
                return removed
            for name in entries:
                os.remove(os.path.join(d, name))
            os.rmdir(d)
        except OSError:
            return removed
        removed.append(d)
        d = os.path.dirname(d)


def snapshot_note(marker: dict) -> str | None:
    snap = marker.get("snapshot")
    if not snap:
        return None
    where = f"{snap.get('repository_id')} @ {(snap.get('revision') or '')[:12]}"
    if not snap.get("built_by_poc"):
        return (f"{where}: already indexed when this checkout was checked (by someone else, or by an earlier PoC "
                "run whose checkout is gone); nothing to remove now")
    when = (snap.get("at") or "")[:10]
    if "local" in str(snap.get("storage") or "").lower():
        return (f"{where}: on-device snapshot the PoC built on {when}; the CLI's own cleanup removes it during later "
                "`jbcontext index` runs of this repository")
    return (f"{where}: built by the PoC on {when} and left on the server, which deletes it about 14 days after its "
            "last search. It can't be removed alone: `jbcontext remove-index` removes all your snapshots of the "
            "repository")


def gone(path: str) -> bool:
    """The folder no longer exists, as opposed to being out of reach: its parent is there. A home on an unmounted
    or locked volume is out of reach, and must keep its entry and its revision pins."""
    return not os.path.exists(path) and os.path.isdir(os.path.dirname(path.rstrip("\\/")))


def tidy_places(homes: list[str], places_path: str) -> list[str]:
    """Removes the now-empty folders this script created and drops the entries of homes that are gone."""
    pruned = []
    for d in [os.path.join(h, ".active") for h in homes] + [checkouts_dir(h) for h in homes] + homes:
        pruned += prune_owned_dirs(d)
    if os.path.isdir(default_home()):
        with places_lock():
            places = read_json(places_path, None)
            if isinstance(places, dict):
                removed_now = {path_key(d) for d in pruned}  # their parents may be gone too: not "out of reach"
                kept = [p for p in places.get("homes") or [] if not gone(p) and path_key(p) not in removed_now]
                try:
                    if kept:
                        write_json(places_path, {"homes": kept})
                    else:
                        os.remove(places_path)
                except OSError:
                    pass
        if not os.path.exists(places_path):
            remove_quietly(places_path + ".lock")
    return pruned + prune_owned_dirs(default_home())


def cmd_cleanup(args) -> int:
    try:
        return _cleanup(args)
    finally:
        if _ACTIVE.get("path"):  # left early: refused, declined or failed
            release_active_lock()
            prune_owned_dirs(os.path.join(default_home(), ".active"))


def _cleanup(args) -> int:
    if not args.dry_run:
        # Held until the deletions are done: a check or run starting meanwhile sees it and refuses.
        try:
            hold_active_lock(default_home(), CLEANUP_LOCK)
        except Fail:
            raise Fail("another cleanup is in progress; let it finish") from None
    # Every home: the default one, those used before (listed in the default home), and the one given.
    places_path = os.path.join(default_home(), PLACES_FILE)
    places = read_json(places_path, {}) or {}
    homes = list(dict.fromkeys([default_home(), *places.get("homes", []), poc_home(args)]))
    checkout_dirs = [checkouts_dir(h) for h in homes]
    active = active_runs(homes)
    if active:
        raise Fail("a check or run is in progress; wait for it to finish or stop it, then re-run cleanup:\n"
                   + indent("\n".join(active)))
    filt = CleanupFilter(args.repo, args.revision)
    cwd = path_key(os.getcwd())

    checkouts, unmarked = [], []
    for parent in checkout_dirs:
        if not os.path.isdir(parent):
            continue
        for name in sorted(os.listdir(parent)):
            path = os.path.join(parent, name)
            if name.startswith(".") or not os.path.isdir(path):
                continue
            marker = read_checkout_marker(path)
            if marker is None:
                if not filt.narrowed or (CHECKOUT_NAME_RE.fullmatch(name) and filt.matches_name(name)):
                    unmarked.append(path)
            elif filt.matches(marker):
                checkouts.append((path, marker))
    for path, _ in checkouts:
        if cwd == path_key(path) or cwd.startswith(path_key(path) + os.sep):
            raise Fail(f"the current directory is inside {path}; run cleanup from another directory")

    config_path = os.path.join(jbc_home(), "config.json")
    config = read_json(config_path) if os.path.isfile(config_path) else None
    if os.path.isfile(config_path) and not isinstance(config, dict):
        raise Fail(f"{config_path} is not valid JSON; nothing was changed")
    targets = {path_key(p) for p, _ in checkouts}
    checkout_dir_keys = {path_key(w) for w in checkout_dirs}
    pins = []
    for key in ((config or {}).get("projects") or {}):
        name = os.path.basename(key.rstrip("\\/"))
        if path_key(key) in targets:
            pins.append(key)
        elif (path_key(os.path.dirname(key.rstrip("\\/"))) in checkout_dir_keys and gone(key)
              and CHECKOUT_NAME_RE.fullmatch(name) and filt.matches_name(name)):
            pins.append(key)  # its checkout is already gone

    cache_root = claude_cache_root()
    caches = set()
    if os.path.isdir(cache_root):
        for p, _ in checkouts:
            caches.update(os.path.join(cache_root, claude_cache_name(v)) for v in {os.path.abspath(p), os.path.realpath(p)})
        if not filt.narrowed:
            tmp = tempfile.gettempdir()
            prefixes = {claude_cache_name(os.path.join(v, TEMP_PREFIX + "preflight-")) for v in {tmp, os.path.realpath(tmp)}}
            caches.update(os.path.join(cache_root, n) for n in os.listdir(cache_root)
                          if any(n.startswith(px) for px in prefixes))
    caches = sorted(c for c in caches if os.path.isdir(c))

    temps, helpers = [], []
    if not filt.narrowed:
        tmp = tempfile.gettempdir()
        # A shared /tmp also holds other users' runs: only the user's own items.
        temps = [os.path.join(tmp, n) for n in sorted(os.listdir(tmp)) if n.startswith(TEMP_PREFIX)
                 and (not hasattr(os, "getuid") or os.lstat(os.path.join(tmp, n)).st_uid == os.getuid())]
        for r in args.results:
            if not os.path.isfile(os.path.join(r, "config.json")):
                log(f"--results {r}: not a results directory (no config.json); left alone")
        results = glob.glob(os.path.join("poc-results", "*")) + args.results
        for d in dict.fromkeys(os.path.realpath(r) for r in results if os.path.isfile(os.path.join(r, "config.json"))):
            helpers += [os.path.join(d, s) for s in (".bin", ".air-context") if os.path.isdir(os.path.join(d, s))]

    notes = [n for n in (snapshot_note(m) for _, m in checkouts) if n]
    print()
    print("PoC cleanup in " + ", ".join(short_home(w) for w in checkout_dirs if os.path.isdir(w) or w == checkout_dirs[0])
          + (f" for {args.repo or ''} {args.revision or ''}".rstrip() if filt.narrowed else ""))
    sections = [
        ("Checkouts", [f"{short_home(p)}  ({m.get('url') or m.get('local')} @ {m.get('sha', '')[:12]})" for p, m in checkouts]),
        (f"Revision pins in {short_home(config_path)}", pins),
        ("Claude Code cache folders", [short_home(c) for c in caches]),
        ("Temporary folders and files", temps),
        ("Helper folders in results (the results themselves stay)", helpers),
    ]
    for title, items in sections:
        if items:
            print(f"  {title} ({len(items)}):")
            for item in items:
                print(f"    {item}")
    if not any(items for _, items in sections):
        print("  Nothing to remove.")
    if unmarked:
        print(f"  Left in place, not created by this version of the script ({len(unmarked)}); delete them by hand if they "
              "are PoC checkouts, then re-run cleanup to remove their revision pins:")
        for p in unmarked:
            print(f"    {short_home(p)}")
    if notes:
        print("  Snapshots (not removed):")
        for n in notes:
            print(f"    {n}")
    print()
    if args.dry_run:
        return 0
    if not any(items for _, items in sections):
        release_active_lock()
        tidy_places(homes, places_path)  # empty folders and stale list entries only; nothing to ask about
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            raise Fail("cleanup deletes what is listed above; re-run with --yes to confirm (there is no terminal to ask in)")
        if input("Delete everything listed above? [y/N] ").strip().lower() not in ("y", "yes"):
            log("Nothing was deleted")
            return 0
    active = active_runs(homes)  # a run that was already starting while the list was shown
    if active:
        raise Fail("a check or run started; nothing was deleted. Re-run cleanup once it has finished:\n"
                   + indent("\n".join(active)))

    failures = []

    def attempt(what: str, fn, *a) -> bool:
        try:
            fn(*a)
            return True
        except Exception as e:  # report and go on: one stuck item must not leave the rest behind
            failures.append(f"{what}: {e}")
            return False

    done = {"checkout": 0, "revision pin": 0, "cache folder": 0, "temporary item": 0, "results helper folder": 0}
    for path, marker in checkouts:
        attempt(f"git's file-system monitor in {path}", stop_git_monitor, path)
        if attempt(f"checkout {path}", remove_tree, path):
            done["checkout"] += 1
        elif os.path.isdir(path) and read_checkout_marker(path) is None:
            # Its .git went first: mark what is left again, so the next cleanup still finishes it.
            attempt(f"mark of {path}", lambda: (make_private_dirs(os.path.join(path, ".git")),
                                                write_json(checkout_marker(path), marker)))
    if pins and attempt(f"revision pins in {config_path}", remove_project_pins, config_path, pins):
        done["revision pin"] = len(pins)
    for kind, items in (("cache folder", caches), ("results helper folder", helpers)):
        done[kind] = sum(attempt(p, remove_tree, p) for p in items)
    done["temporary item"] = sum(attempt(p, remove_tree if os.path.isdir(p) and not os.path.islink(p) else os.remove, p)
                                 for p in temps)
    release_active_lock()
    pruned = tidy_places(homes, places_path)

    log("Removed " + ", ".join(f"{n} {kind}(s)" for kind, n in done.items())
        + (f", and {', '.join(short_home(p) for p in pruned)}" if pruned else ""))
    if failures:
        log("Could not remove:\n" + indent("\n".join(failures)))
        return 1
    return 0


def cmd_check(args) -> int:
    start_check_or_run(args)
    if args.out:
        make_private_dirs(args.out)
        start_log(os.path.join(args.out, "check.log"))
    templates = load_templates(args.templates)
    jbc_path()
    log(f"Air Context: {first_line([jbc_path(), '--version']) or 'unknown version'}")
    records = Checker(args).check_all(templates, args.repo, args.revision)
    # The checkout's resets started git's file-system monitor; nothing uses it once check exits.
    for path in sorted({r["path"] for r in records if r.get("path")}):
        stop_git_monitor(path)
    print_checks(records)
    if args.out:
        write_json(os.path.join(args.out, "checks.json"), records)
    return 0 if all(r["ok"] for r in records) else 2


def results_dir(slug: str, repo_key: str, agent, fresh: bool) -> str:
    """./poc-results/<repo>-<agent>-<model>[-<effort>]: the same command finds its earlier runs. A folder of that
    name holding another repository gets a suffix; --fresh starts a timestamped folder instead."""
    name = "-".join([slug, agent.name, agent.model or "default"] + ([agent.effort] if agent.effort else []))
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name)
    if fresh:
        return os.path.join("poc-results", f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{name}")
    path = os.path.join("poc-results", name)
    held = (read_json(os.path.join(path, "config.json")) or {}).get("repo_key")
    if held and held != repo_key:
        path += "-" + hashlib.sha256(repo_key.encode("utf-8")).hexdigest()[:6]
    return path


_RESULTS_LOCKS: list = []


def lock_results(out_dir: str) -> None:
    """Held until the process exits; the file stays, so two runs always lock the same one."""
    fd = os.open(os.path.join(out_dir, RESULTS_LOCK), os.O_RDWR | os.O_CREAT, 0o600)
    if not _try_lock(fd):
        os.close(fd)
        raise Fail(f"another run is writing to {out_dir}; wait for it to finish, or pass --fresh or --out")
    _RESULTS_LOCKS.append(fd)


def cmd_run(args) -> int:
    start_check_or_run(args)
    templates = load_templates(args.templates)
    agent = AGENTS[args.agent](args)
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    if not arms or any(a not in ARMS for a in arms):
        raise Fail(f"--arms takes a comma-separated subset of {', '.join(ARMS)}")
    prices = dict(PRICES)
    if args.prices:
        extra = read_json(args.prices)
        if not isinstance(extra, dict):
            raise Fail(f"{args.prices}: expected {{\"model\": [input, cache_read, cache_write, output], ...}}")
        prices.update({k.lower(): tuple(v) for k, v in extra.items()})
    else:
        extra = None

    if args.out and args.fresh:
        raise Fail("--out and --fresh exclude each other")
    src = resolve_source(args.repo)
    repo_key = url_key(src["url"]) if src["url"] else src["local"] or args.repo
    out_dir = os.path.realpath(args.out or results_dir(repo_slug(src), repo_key, agent, args.fresh))
    make_private_dirs(out_dir)
    lock_results(out_dir)
    start_log(os.path.join(out_dir, "run.log"))
    log(f"Results: {out_dir}")
    log(f"Detailed log: {os.path.join(out_dir, 'run.log')}")
    block_dir = blocked_jbcontext_dir(os.path.join(out_dir, ".bin"))

    config = read_json(os.path.join(out_dir, "config.json")) or {}
    if config and (config.get("agent") != agent.name or config.get("model") != agent.model
                   or config.get("effort") != agent.effort):
        raise Fail(f"{out_dir} holds results for {config.get('agent')} {config.get('model')} "
                   f"{config.get('effort')}; use another --out")
    if config.get("repo_key") and config["repo_key"] != repo_key:
        raise Fail(f"{out_dir} holds results for {config['repo_key']}; use another --out")
    config.update({
        "tool_version": TOOL_VERSION, "repo": args.repo, "repo_key": repo_key, "revision": args.revision, "agent": agent.name, "agent_label": agent.label, "agent_version": agent.version(),
        "model": agent.model, "effort": agent.effort, "runs": args.runs, "arms": arms, "warmup": not args.no_warmup,
        "subagents": bool(args.subagents), "timeout_s": args.timeout, "prices": extra or config.get("prices"), "templates_file": os.path.realpath(args.templates), "templates": templates,
        "jbcontext_version": first_line([jbc_path(), "--version"]), "platform": platform.platform(),
        "started_at": config.get("started_at") or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    })
    write_json(os.path.join(out_dir, "config.json"), config)
    detail("config: " + json.dumps({k: v for k, v in config.items() if k != "templates"}, ensure_ascii=False))
    detail(f"templates ({len(templates)}): " + ", ".join(t["id"] for t in templates))

    preflight(agent, out_dir, block_dir)

    log("Checking the repository")
    checks = Checker(args).check_all(templates, args.repo, args.revision)
    write_json(os.path.join(out_dir, "checks.json"), checks)
    print_checks(checks)
    ready = [(t, c) for t, c in zip(templates, checks) if c["ok"]]
    if not ready:
        raise Fail("the repository or every task failed the checks; see above")
    if len(ready) < len(templates) and not args.keep_going:
        raise Fail("some tasks did not pass the checks; fix them or pass --keep-going to run the rest")

    bundle = None
    if "with" in arms:
        bundle = install_air_context(agent.name, shlex.split(args.setup or ""), os.path.join(out_dir, ".air-context"))
        config["air_context_setup"] = {k: bundle[k] for k in ("flags", "files", "output")}
        write_json(os.path.join(out_dir, "config.json"), config)
        log(f"Air Context bundle for {agent.label}: {', '.join(bundle['files'])}")

    # The report shows the runs this invocation asks for: these tasks, arms and seeds, with these fingerprints.
    fingerprints = {t["id"]: {arm: run_fingerprint(t, c, arm, args) for arm in arms} for t, c in ready}
    config["fingerprints"] = fingerprints
    write_json(os.path.join(out_dir, "config.json"), config)
    versions = {"agent": config.get("agent_version")}

    results_path = os.path.join(out_dir, "results.jsonl")
    total = args.runs * len(ready) * len(arms)
    done = 0
    try:
        for seed in range(1, args.runs + 1):
            for t, check in ready:
                order = arms if seed % 2 else list(reversed(arms))
                for arm in order:
                    done += 1
                    run_dir = os.path.join(out_dir, "runs", t["id"], f"{arm}-{seed}")
                    metrics_path = os.path.join(run_dir, "metrics.json")
                    prev = read_json(metrics_path)
                    fp = fingerprints[t["id"]][arm]
                    why = reuse_blocker(prev, fp) if isinstance(prev, dict) else None
                    if isinstance(prev, dict) and prev.get("status") == "ok" and why is None:
                        if prev.get("expected_files") != t["expected_files"] and reparse_run(metrics_path, config,
                                                                                             t["expected_files"]):
                            log(f"[{done}/{total}] {t['id']} {arm} run {seed}: kept from an earlier invocation, "
                                "re-scored for the new expected files")
                        else:
                            log(f"[{done}/{total}] {t['id']} {arm} run {seed}: kept from an earlier invocation")
                        continue
                    log(f"[{done}/{total}] {t['id']} {arm} run {seed}"
                        + (f": runs again, {why}" if why and prev.get("status") == "ok" else ""))
                    shutil.rmtree(run_dir, ignore_errors=True)  # nothing of an earlier attempt mixes in
                    ident = {"fingerprint": fp, "versions": {**versions, **({"jbcontext": config.get("jbcontext_version")}
                                                                          if arm == "with" else {})}}
                    try:
                        m = run_one(agent, t, check, arm, seed, args, out_dir, bundle, block_dir, prices, ident)
                    except Fail as e:
                        detail("run failed:\n" + indent(traceback.format_exc()))
                        m = {"template": t["id"], "arm": arm, "seed": seed, "agent": agent.name, "status": "error",
                             "error": str(e)[:500], "model": agent.model, "effort": agent.effort, **ident}
                        os.makedirs(run_dir, exist_ok=True)  # emptied above; the failure may come before run_one made it
                        write_json(metrics_path, m)
                    if arm == "without" and m.get("jbcontext_calls"):
                        log("    WARNING: the run without Air Context still called jbcontext; check the agent's shell "
                            "profile for a PATH entry that puts ~/.jbcontext/bin first")
                    with open(results_path, "a", encoding="utf-8") as f:
                        f.write(json.dumps({k: v for k, v in m.items() if k not in ("calls", "answer", "hooks")},
                                           ensure_ascii=False) + "\n")
                    log(f"    {m['status']}: explore {fmt_dur(m.get('explore_s'))} ({m.get('explore_calls')} calls), "
                        f"total {fmt_dur(m.get('wall_s'))}, {fmt_usd(m.get('cost_usd'))}"
                        + (f", file at {fmt_dur(m['file_found_s'])}" if m.get("file_found_s") is not None else "")
                        + (f" — {m['error']}" if m.get("error") else ""))
    except KeyboardInterrupt:
        p = _current.get("proc")
        if p:
            kill_group(p)
        log("Interrupted; writing the report for the runs so far (re-run with the same --out to continue)")
        build_report(out_dir)
        return 130
    finally:
        shutil.rmtree(os.path.join(out_dir, ".air-context"), ignore_errors=True)
        shutil.rmtree(os.path.join(out_dir, ".bin"), ignore_errors=True)  # recreated by a resumed run
        for path in sorted({c["path"] for _, c in ready}):
            stop_git_monitor(path)
    path = build_report(out_dir)
    log(f"Report: {path}")
    if not args.no_open:
        open_report(path)
    return 0


def open_report(path: str) -> None:
    """Opens the report in a desktop browser; never in CI, over SSH or in a pipe."""
    if not (sys.stdin.isatty() and sys.stderr.isatty()) or os.environ.get("SSH_CONNECTION") or os.environ.get("CI"):
        return
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        elif os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        elif (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    except OSError:
        pass


def cmd_report(args) -> int:
    out_dir = os.path.realpath(args.results)
    if not os.path.isfile(os.path.join(out_dir, "config.json")):
        raise Fail(f"{out_dir} has no config.json; point at a directory written by `run`")
    config_path = os.path.join(out_dir, "config.json")
    if args.templates:
        if not args.reparse:
            raise Fail("--templates needs --reparse")
        config = read_json(config_path) or {}
        fresh = {t["id"]: t["expected_files"] for t in load_templates(args.templates)}
        for t in config.get("templates") or []:
            if t.get("id") in fresh and fresh[t["id"]] != t.get("expected_files"):
                log(f"  {t['id']}: expected files {t.get('expected_files')} -> {fresh[t['id']]}")
                t["expected_files"] = fresh[t["id"]]
        write_json(config_path, config)
    if args.reparse:
        log(f"Re-parsed {reparse_runs(out_dir, read_json(config_path) or {})} run(s)")
    path = build_report(out_dir, args.output)
    log(f"Report: {path}")
    if not args.no_open:
        open_report(path)
    return 0


# --- Aggregation

METRICS = ("explore_s", "explore_cost_usd", "explore_calls", "explore_tokens", "wall_s", "cost_usd", "file_found_s")


def load_runs(out_dir: str) -> list[dict]:
    runs = []
    for path in sorted(glob.glob(os.path.join(out_dir, "runs", "*", "*", "metrics.json"))):
        m = read_json(path)
        if isinstance(m, dict):
            runs.append(m)
    return runs


def planned_runs(config: dict, runs: list[dict]) -> list[dict]:
    """The runs the last invocation asked for: its tasks, arms and seeds, recorded with its fingerprints. Others stay
    on disk, for a later invocation that asks for them again."""
    if "fingerprints" not in config:  # written before runs had fingerprints
        return runs
    fps = config["fingerprints"] or {}
    arms, n = config.get("arms") or list(ARMS), config.get("runs") or 1
    return [r for r in runs if r.get("arm") in arms and isinstance(r.get("seed"), int) and r["seed"] <= n
            and r.get("fingerprint") is not None and fps.get(r.get("template"), {}).get(r.get("arm")) == r["fingerprint"]]


def mixed_versions(runs: list[dict]) -> list[str]:
    """'jbcontext versions: 0.9.21, 0.9.22' for each tool whose version differs between the reported runs."""
    out = []
    for key, label in (("agent", "agent"), ("jbcontext", "jbcontext")):
        seen = sorted({str((r.get("versions") or {}).get(key)) for r in runs
                       if (r.get("versions") or {}).get(key)})
        if len(seen) > 1:
            out.append(f"{label} versions: {', '.join(seen)}")
    return out


def summarize(templates: list[dict], runs: list[dict]) -> dict:
    rows = []
    for t in templates:
        row = {"id": t["id"], "title": t.get("title") or "", "expected": bool(t.get("expected_files"))}
        for arm in ARMS:
            rs = [r for r in runs if r.get("template") == t["id"] and r.get("arm") == arm]
            ok = [r for r in rs if r.get("status") == "ok"]
            agg = {m: median(r.get(m) for r in ok) for m in METRICS}
            agg.update(n=len(ok), failed=len(rs) - len(ok),
                       found=sum(1 for r in ok if r.get("file_found_s") is not None),
                       named=sum(1 for r in ok if r.get("answer_names_expected")),
                       jbcontext=median(r.get("jbcontext_calls") for r in ok))
            row[arm] = agg
        row["saved"] = {m: pct_saved(row["with"][m], row["without"][m]) for m in METRICS}
        rows.append(row)
    ok = [r for r in runs if r.get("status") == "ok"]
    sub_runs = [r for r in ok if r.get("subagent_calls")]
    sub_tasks = sorted({r["template"] for r in sub_runs})
    found = {arm: (sum(1 for r in ok if r["arm"] == arm and r.get("file_found_s") is not None),
                   sum(1 for r in ok if r["arm"] == arm and r.get("expected_files"))) for arm in ARMS}
    named = {arm: (sum(1 for r in ok if r["arm"] == arm and r.get("answer_names_expected")),
                   sum(1 for r in ok if r["arm"] == arm and r.get("expected_files"))) for arm in ARMS}
    return {"rows": rows, "totals": sum_rows(rows), "found": found, "named": named,
            "runs_ok": len(ok), "runs_failed": len(runs) - len(ok),
            "subagent_runs": len(sub_runs), "subagent_tasks": sub_tasks,
            "totals_without_subagent_tasks": sum_rows([r for r in rows if r["id"] not in sub_tasks]) if sub_tasks else None}


def sum_rows(rows: list[dict]) -> dict:
    """Per metric: the task medians summed over the tasks with both arms measured."""
    totals = {}
    for m in METRICS:
        pairs = [(r["with"][m], r["without"][m]) for r in rows
                 if r["with"][m] is not None and r["without"][m] is not None]
        if not pairs:
            totals[m] = None
            continue
        w, wo = sum(p[0] for p in pairs), sum(p[1] for p in pairs)
        totals[m] = {"with": w, "without": wo, "saved": pct_saved(w, wo), "templates": len(pairs),
                     "better": sum(1 for a, b in pairs if a < b)}
    return totals


def print_summary(summary: dict) -> None:
    cols = [("Δ Task cost", "cost_usd"), ("Δ Exploration cost", "explore_cost_usd"),
            ("Δ Task time", "wall_s"), ("Δ Exploration time", "explore_s")]

    def line(label: str, vals: dict) -> str:
        return f"{label[:24]:<24}" + "".join(
            f"{fmt_pct(pct_saved(vals[k]['with'], vals[k]['without'])) if vals.get(k) else '–':>{len(h) + 4}}"
            for h, k in cols)

    head = f"{'Template':<24}" + "".join(f"{h:>{len(h) + 4}}" for h, _ in cols)
    print("\n" + head + "\n" + "-" * len(head))
    for row in summary["rows"]:
        print(line(row["id"], {k: {"with": row["with"][k], "without": row["without"][k]} for _, k in cols}))
    print("-" * len(head))
    print(line("All templates (sum)", summary["totals"]))
    if summary.get("subagent_tasks"):
        print(line("Without subagent tasks", summary["totals_without_subagent_tasks"]))
        print(f"{summary['subagent_runs']} run(s) started subagents, in {', '.join(summary['subagent_tasks'])}: "
              "one such run can decide the totals on its own")
    print()


# --- Report

def build_report(out_dir: str, output: str | None = None) -> str:
    config = read_json(os.path.join(out_dir, "config.json")) or {}
    templates = config.get("templates") or []
    checks = read_json(os.path.join(out_dir, "checks.json"), []) or []
    runs = planned_runs(config, load_runs(out_dir))
    summary = summarize(templates, runs)
    print_summary(summary)
    mixed = mixed_versions(runs)
    for line in mixed:
        log(f"Note: the runs used different {line}")
    data = {"config": config, "templates": templates, "checks": checks, "runs": runs, "summary": summary,
            "mixed_versions": mixed,
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    # Every "<" escaped, not only "</": a "<!--" and a "<script" in the agents' commands or answers otherwise put the
    # HTML parser in a state where the data block's </script> no longer ends it, and the page stays blank.
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    path = output or os.path.join(out_dir, "report.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(REPORT_HTML.replace("__DATA__", payload))
    return path


REPORT_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Air Context PoC</title>
<style>
:root {
  color-scheme: light;
  --bg: #ffffff; --surface: #f5f5f7; --border: #e7e7ea; --grid: #efeff2;
  --text: #18181b; --text-2: #5d5d66; --text-3: #8e8e96;
  --with: #257de0; --with-rest: #b3d3f6;
  --without: #f47230; --without-rest: #fbc9ad;
  --phase: #6b6b74; --phase-rest: #d4d4da;
  --pass: #0a7d1e; --warn: #9a6400; --fail: #c62f30;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --bg: #161618; --surface: #1f1f23; --border: #2e2e34; --grid: #242428;
    --text: #ededef; --text-2: #a3a3ab; --text-3: #73737b;
    --with: #338ced; --with-rest: #1e4370;
    --without: #e76624; --without-rest: #66351c;
    --phase: #a3a3ab; --phase-rest: #3b3b42;
    --pass: #3fbf55; --warn: #e0a526; --fail: #eb6263;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --bg: #161618; --surface: #1f1f23; --border: #2e2e34; --grid: #242428;
  --text: #ededef; --text-2: #a3a3ab; --text-3: #73737b;
  --with: #338ced; --with-rest: #1e4370;
  --without: #e76624; --without-rest: #66351c;
  --phase: #a3a3ab; --phase-rest: #3b3b42;
  --pass: #3fbf55; --warn: #e0a526; --fail: #eb6263;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Roboto, sans-serif; }
main { max-width: 1040px; margin: 0 auto; padding: 40px 16px 72px; }
h1 { font-size: 22px; font-weight: 600; margin: 0; letter-spacing: -0.01em; }
h2 { font-size: 15px; font-weight: 600; margin: 0; }
.sub { color: var(--text-2); margin-top: 2px; }
.meta { color: var(--text-3); font-size: 13px; margin-top: 2px; }
.tiles { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin: 28px 0 8px; }
.tiles-h { margin-top: 28px; color: var(--text-2); font-size: 13px; }
.tiles-h + .tiles { margin-top: 8px; }
@media (max-width: 720px) { .tiles { grid-template-columns: repeat(2, 1fr); } }
.tile { background: var(--surface); border-radius: 12px; padding: 14px 16px; }
.tile .k { color: var(--text-2); font-size: 12px; }
.tile .v { font-size: 30px; font-weight: 600; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; line-height: 1.2; margin-top: 2px; }
.note { color: var(--text-3); font-size: 12px; }
.callout { margin-top: 12px; padding: 10px 12px; border-radius: 8px; background: var(--surface); color: var(--text-2);
  font-size: 13px; line-height: 1.5; }
.callout.warn { border-left: 3px solid var(--warn); }
section { margin-top: 44px; }
.bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 10px; }
.seg { display: inline-flex; background: var(--surface); border-radius: 8px; padding: 2px; }
.seg button { background: transparent; color: var(--text-2); border: 0; border-radius: 6px; padding: 4px 12px; font: inherit;
  font-size: 13px; cursor: pointer; }
.seg button[aria-pressed="true"] { background: var(--bg); color: var(--text); font-weight: 600; box-shadow: 0 0 0 1px var(--border); }
.legend { display: flex; gap: 18px; flex-wrap: wrap; color: var(--text-2); font-size: 12px; margin-bottom: 14px; }
.legend span { display: inline-flex; align-items: center; gap: 6px; }
.legend i { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }
.legend .gap { width: 1px; background: var(--border); align-self: stretch; }
svg { display: block; width: 100%; overflow: visible; }
svg text { fill: var(--text-2); font-size: 12px; font-variant-numeric: tabular-nums; }
svg .strong { fill: var(--text); font-weight: 600; }
svg .name { fill: var(--text); font-size: 13px; }
svg .head { fill: var(--text-3); font-size: 11px; }
.total { padding-bottom: 6px; margin-bottom: 6px; border-bottom: 1px solid var(--border); }
.task { border-radius: 8px; }
.task > .row { cursor: pointer; border-radius: 8px; outline: none; }
.task > .row:hover, .task > .row:focus-visible { background: var(--surface); }
.task .chev { transition: transform .15s; transform-origin: center; transform-box: fill-box; }
.task.open .chev { transform: rotate(90deg); }
.panel { display: none; padding: 4px 0 18px; margin-bottom: 8px; border-bottom: 1px solid var(--border); }
.task.open .panel { display: block; }
.task:last-child .panel { border-bottom: 0; margin-bottom: 0; }
.panel .prompt { color: var(--text-2); font-size: 13px; margin: 2px 0 4px; max-width: 820px; }
details { margin-top: 10px; border-top: 1px solid var(--border); padding-top: 10px; }
summary { cursor: pointer; color: var(--text-2); font-size: 13px; }
summary::marker { color: var(--text-3); }
table { border-collapse: collapse; width: 100%; font-size: 13px; font-variant-numeric: tabular-nums; margin-top: 10px; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--border); vertical-align: top; }
th { color: var(--text-3); font-weight: 500; font-size: 12px; }
td.n, th.n { text-align: right; white-space: nowrap; }
td b { font-weight: 600; }
th.grp { text-align: right; color: var(--text-2); border-bottom: 0; padding-bottom: 0; }
th.g, td.g { padding-left: 24px; }
tr.sum td { font-weight: 600; }
th[rowspan] { vertical-align: bottom; }
.scroll { overflow-x: auto; }
.st-pass { color: var(--pass); } .st-warn { color: var(--warn); } .st-fail { color: var(--fail); }
.q { margin-top: 20px; } .q:first-of-type { margin-top: 8px; }
.qh { font-weight: 600; font-size: 13px; }
.qp { color: var(--text-2); font-size: 13px; margin-top: 2px; max-width: 820px; }
.ans { margin-top: 10px; }
.ans .h { color: var(--text-2); font-size: 12px; margin-bottom: 4px; }
pre { white-space: pre-wrap; background: var(--surface); border-radius: 8px; padding: 10px 12px; font-size: 12px;
  max-height: 320px; overflow: auto; margin: 0; }
#tip { position: fixed; pointer-events: none; background: var(--text); color: var(--bg); font-size: 12px; padding: 6px 9px;
  border-radius: 6px; max-width: 420px; display: none; z-index: 10; white-space: pre-wrap; word-break: break-word; }
</style>
</head>
<body>
<main id="app"></main>
<div id="tip"></div>
<script id="data" type="application/json">__DATA__</script>
<script>
(function () {
  const D = JSON.parse(document.getElementById('data').textContent);
  const S = D.summary, C = D.config || {}, T = S.totals || {};
  const app = document.getElementById('app');
  const NS = 'http://www.w3.org/2000/svg';
  const ARM = { without: 'Without', with: 'With Air Context' };

  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null) continue;
      if (k === 'class') e.className = v; else if (k === 'text') e.textContent = v; else e.setAttribute(k, v);
    }
    for (const k of kids) if (k != null) e.append(k);
    return e;
  }
  function sv(tag, attrs) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v != null) e.setAttribute(k, v);
    return e;
  }
  function txt(x, y, s, attrs) { const t = sv('text', Object.assign({ x, y }, attrs || {})); t.textContent = s; return t; }

  const dur = s => s == null ? '–' : s < 90 ? Math.round(s) + ' s' :
    Math.floor(s / 60) + ':' + String(Math.round(s % 60)).padStart(2, '0');
  const usd = v => v == null ? '–' : v >= 0.1 ? '$' + v.toFixed(2) : '$' + v.toFixed(3);
  const kt = v => v == null ? '–' : v >= 1e6 ? (v / 1e6).toFixed(1) + 'M' : Math.round(v / 1000) + 'k';
  const pct = p => p == null ? '–' : (p >= 0 ? '−' : '+') + Math.abs(Math.round(p * 100)) + '%';
  const change = (w, wo) => (w == null || wo == null || !wo) ? null : (wo - w) / wo;
  const MODES = {
    time: { explore: 'explore_s', total: 'wall_s', fmt: dur },
    cost: { explore: 'explore_cost_usd', total: 'cost_usd', fmt: usd },
  };
  let mode = 'cost';

  const tip = document.getElementById('tip');
  document.addEventListener('mousemove', e => {
    const t = e.target.closest && e.target.closest('[data-tip]');
    if (!t) { tip.style.display = 'none'; return; }
    tip.textContent = t.getAttribute('data-tip');
    tip.style.display = 'block';
    const w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.min(e.clientX + 12, window.innerWidth - w - 8) + 'px';
    tip.style.top = (e.clientY + 14 + h > window.innerHeight ? e.clientY - h - 10 : e.clientY + 14) + 'px';
  });

  // Header
  const tpls = D.templates || [];
  const checks = D.checks || [];
  const repoName = u => (u || '').replace(/^[a-z+]+:\/\//, '').replace(/^[^@\/]+@/, '').replace(/\.git$/, '');
  const repos = [...new Set(checks.map(c => repoName(c.url || c.repo)).filter(Boolean))];
  const shas = [...new Set(checks.map(c => c.sha).filter(Boolean))];
  app.append(el('h1', { text: 'Air Context PoC' }));
  if (repos.length) app.append(el('div', { class: 'sub', text: repos.join(', ') + (shas.length === 1 ? ' @ ' + shas[0].slice(0, 10) : '') }));
  const runs = C.runs || 1;
  app.append(el('div', { class: 'meta', text: [C.agent_label || C.agent, C.model, C.effort ? C.effort + ' effort' : null,
    tpls.length + ' task' + (tpls.length === 1 ? '' : 's') + ' × ' + runs + ' run' + (runs === 1 ? '' : 's'),
    (C.started_at || D.generated_at || '').slice(0, 10)].filter(Boolean).join(' · ') }));
  for (const m of D.mixed_versions || []) app.append(el('div', { class: 'meta', text: 'Runs made with different ' + m }));

  // Tiles: change with Air Context, summed over tasks
  app.append(el('div', { class: 'tiles-h', text: 'With Air Context:' }));
  const tiles = el('div', { class: 'tiles' });
  for (const [label, key] of [['Task cost', 'cost_usd'], ['Task time', 'wall_s'], ['Exploration cost', 'explore_cost_usd'], ['Exploration time', 'explore_s']]) {
    const t = T[key];
    tiles.append(el('div', { class: 'tile' }, el('div', { class: 'k', text: label }),
      el('div', { class: 'v', text: t ? pct(t.saved) : '–' })));
  }
  app.append(tiles);

  // Subagents: one run that starts them can outweigh every other run
  const subTasks = S.subagent_tasks || [];
  if (subTasks.length) {
    const X = S.totals_without_subagent_tasks || {};
    const alt = [['task cost', 'cost_usd'], ['task time', 'wall_s'], ['exploration cost', 'explore_cost_usd'], ['exploration time', 'explore_s']]
      .map(([l, k]) => l + ' ' + (X[k] ? pct(X[k].saved) : '–')).join(', ');
    app.append(el('div', { class: 'callout warn', text: `${S.subagent_runs} run${S.subagent_runs === 1 ? '' : 's'} started subagents, in ` +
      `${subTasks.join(', ')}. Whether an agent starts them is random, and such a run costs and takes many times more than one ` +
      `that does not, so these tasks can decide the totals on their own. Without them: ${alt}.` }));
  }
  if (C.subagents === false) {
    app.append(el('div', { class: 'callout', text: 'Subagents were off in these runs. Whether an agent starts them is random: ' +
      'at high effort, a broad task fans out to hundreds of subagent calls in one run and to none in the next, which moves ' +
      'that task\'s cost and time more than Air Context does. With them off, both arms explore in the main session. ' +
      'Re-run with --subagents to measure with them.' }));
  }

  // Sessions
  const sec = el('section');
  const seg = el('div', { class: 'seg', role: 'group', 'aria-label': 'Measure' });
  for (const [m, label] of [['cost', 'Cost'], ['time', 'Time']]) {
    const b = el('button', { type: 'button', 'aria-pressed': String(m === mode), text: label });
    b.onclick = () => { mode = m; [...seg.children].forEach(x => x.setAttribute('aria-pressed', String(x === b))); draw(); };
    seg.append(b);
  }
  sec.append(el('div', { class: 'bar' }, el('h2', { text: 'Sessions' }), seg));
  const sw = (bg) => el('i', { style: 'background:' + bg });
  sec.append(el('div', { class: 'legend' },
    el('span', {}, sw('var(--without)'), 'Without'), el('span', {}, sw('var(--with)'), 'With Air Context'),
    el('span', { class: 'gap' }),
    el('span', {}, sw('var(--phase)'), 'Exploration'), el('span', {}, sw('var(--phase-rest)'), 'Rest of session')));
  const totalBox = el('div', { class: 'total' });
  const listBox = el('div');
  sec.append(totalBox, listBox);
  app.append(sec);

  function niceStep(max) {
    const raw = max / 5;
    if (mode === 'time') return [5, 10, 15, 20, 30, 60, 120, 180, 300, 600, 900, 1200, 1800, 3600].find(s => s >= raw) || 3600;
    const p = Math.pow(10, Math.floor(Math.log10(raw)));
    return [1, 2, 2.5, 5, 10].map(m => m * p).find(s => s >= raw) || raw;
  }

  function geom(W, xmax, bh) {
    const narrow = W < 600;
    const labelW = narrow ? 0 : Math.min(210, Math.round(W * 0.23));
    const colE = narrow ? 56 : 76, colT = narrow ? 0 : 64, colD = narrow ? 54 : 92;
    const x0 = labelW, plotW = Math.max(60, W - labelW - colE - colT - 2 * colD - 10);
    return { W, narrow, labelW, colE, colT, colD, x0, plotW, xmax: xmax || 1, bh,
      x: v => x0 + Math.max(0, Math.min(v, xmax || 1)) / (xmax || 1) * plotW,
      eX: x0 + plotW + 10 + colE, tX: x0 + plotW + 10 + colE + colT, deX: W - colD, dX: W };
  }

  function grid(svg, g, y1, y2) {
    const step = niceStep(g.xmax);
    for (let v = step; v <= g.xmax + 1e-9; v += step)
      svg.append(sv('line', { x1: g.x(v), x2: g.x(v), y1, y2, stroke: 'var(--grid)', 'stroke-width': 1 }));
  }

  function axis(g) {
    const svg = sv('svg', { viewBox: `0 0 ${g.W} 18`, 'aria-hidden': 'true' });
    const step = niceStep(g.xmax), fmt = MODES[mode].fmt;
    for (let v = 0; v <= g.xmax + 1e-9; v += step)
      svg.append(txt(g.x(v), 12, v === 0 ? (mode === 'time' ? '0' : '$0') : fmt(v), { 'text-anchor': v === 0 ? 'start' : 'middle', class: 'head' }));
    return svg;
  }

  function header(g) {
    const svg = sv('svg', { viewBox: `0 0 ${g.W} 16`, 'aria-hidden': 'true' });
    svg.append(txt(g.eX, 11, g.narrow ? 'Expl.' : 'Exploration', { 'text-anchor': 'end', class: 'head' }));
    if (g.colT) svg.append(txt(g.tX, 11, 'Task', { 'text-anchor': 'end', class: 'head' }));
    svg.append(txt(g.deX, 11, g.narrow ? 'Expl. Δ' : 'Exploration Δ', { 'text-anchor': 'end', class: 'head' }));
    svg.append(txt(g.dX, 11, 'Task Δ', { 'text-anchor': 'end', class: 'head' }));
    return svg;
  }

  // One session bar: solid exploration, 2px gap, light rest; rounded end on the right only.
  function phaseBar(svg, g, y, arm, explore, total, tips) {
    if (total == null) { svg.append(txt(g.x0 + 2, y + g.bh - 3, 'no run', { class: 'head' })); return; }
    explore = Math.min(explore || 0, total);
    const xe = g.x(explore), xt = g.x(total), r = Math.min(4, g.bh / 2);
    const solid = arm === 'with' ? 'var(--with)' : 'var(--without)';
    const light = arm === 'with' ? 'var(--with-rest)' : 'var(--without-rest)';
    const restW = xt - xe - 2;
    const roundEnd = (x, w, fill) => w <= r ? sv('rect', { x, y, width: Math.max(w, 1), height: g.bh, fill }) :
      sv('path', { d: `M${x},${y}h${w - r}a${r},${r} 0 0 1 ${r},${r}v${g.bh - 2 * r}a${r},${r} 0 0 1 -${r},${r}h-${w - r}z`, fill });
    let a, b = null;
    if (restW > 1) {
      a = sv('rect', { x: g.x0, y, width: Math.max(xe - g.x0, 1), height: g.bh, fill: solid });
      b = roundEnd(xe + 2, restW, light);
    } else {
      a = roundEnd(g.x0, Math.max(xt - g.x0, 1), solid);
    }
    a.setAttribute('data-tip', tips[0]);
    svg.append(a);
    if (b) { b.setAttribute('data-tip', tips[1]); svg.append(b); }
  }

  function values(svg, g, y, m, explore, total) {
    svg.append(txt(g.eX, y, m.fmt(explore), { 'text-anchor': 'end', class: 'strong' }));
    if (g.colT) svg.append(txt(g.tX, y, m.fmt(total), { 'text-anchor': 'end' }));
  }

  // A block of bars sharing a label (task) or labelled one by one (All tasks, runs).
  function block(g, bars, opts) {
    const gap = opts.gap || 4, pad = opts.pad == null ? 8 : opts.pad, top = g.narrow && opts.label ? 18 : 0;
    const nameH = g.narrow && bars.some(b => b.name) ? 14 : 0;
    const h = top + pad * 2 + bars.length * (g.bh + nameH) + (bars.length - 1) * gap;
    const svg = sv('svg', { viewBox: `0 0 ${g.W} ${h}`, role: 'img', 'aria-label': opts.aria || '' });
    grid(svg, g, 0, h);
    const m = MODES[mode];
    const midY = (top + h) / 2 + 4;
    if (opts.label) {
      if (g.narrow) svg.append(txt(0, 13, opts.label, { class: 'name' }));
      else {
        const fit = Math.max(6, Math.floor((g.labelW - (opts.chevron ? 16 : 0) - 10) / 7.2));
        const name = opts.label.length > fit ? opts.label.slice(0, fit - 1) + '…' : opts.label;
        svg.append(txt(opts.chevron ? 16 : 0, (h + 8) / 2, name, { class: 'name', 'data-tip': name === opts.label ? null : opts.label }));
        if (opts.chevron) svg.append(sv('path', { class: 'chev', d: `M3,${h / 2 - 4}l4,4l-4,4`, fill: 'none', stroke: 'var(--text-3)', 'stroke-width': 1.5, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));
      }
    }
    bars.forEach((b, i) => {
      const y = top + pad + nameH + i * (g.bh + gap + nameH);
      if (b.name && !g.narrow) svg.append(txt(g.labelW - 10, y + g.bh - 3, b.name, { 'text-anchor': 'end', class: b.nameClass || 'name' }));
      if (b.name && g.narrow) svg.append(txt(g.x0 + 4, y - 3, b.name, { class: 'head' }));
      phaseBar(svg, g, y, b.arm, b.explore, b.total, b.tips);
      values(svg, g, y + g.bh - 3, m, b.explore, b.total);
    });
    if (opts.deltas) {
      if (opts.deltas[0] != null) svg.append(txt(g.deX, midY, pct(opts.deltas[0]), { 'text-anchor': 'end', class: 'strong' }));
      if (opts.deltas[1] != null) svg.append(txt(g.dX, midY, pct(opts.deltas[1]), { 'text-anchor': 'end', class: 'strong' }));
    }
    return svg;
  }

  const n = k => k == null ? '' : k;
  function tipsFor(m, who, e, t, extra) {
    return [`${who}\nExploration ${m.fmt(e)}${extra ? ' · ' + extra : ''}`, `${who}\nRest of session ${m.fmt(t == null || e == null ? null : t - e)} · task ${m.fmt(t)}`];
  }

  function draw() {
    const m = MODES[mode];
    const W = Math.max(320, listBox.clientWidth || 720);
    totalBox.textContent = ''; listBox.textContent = '';

    const rows = S.rows.filter(r => r.with[m.total] != null || r.without[m.total] != null);
    const single = rows.length === 1;
    if (single && firstDraw) openTasks.add(rows[0].id);
    firstDraw = false;

    // All tasks (a single task is its own total)
    const te = T[m.explore], tt = single ? null : T[m.total];
    if (tt) {
      const g = geom(W, Math.max(tt.with, tt.without), 20);
      const bars = ['without', 'with'].map(arm => ({ arm, name: ARM[arm], explore: te ? te[arm] : null, total: tt[arm],
        tips: tipsFor(m, ARM[arm] + ' · all tasks', te ? te[arm] : null, tt[arm]) }));
      totalBox.append(header(g), block(g, bars, { deltas: [te ? te.saved : null, tt.saved], aria: 'All tasks' }), axis(g));
    }

    // Per task, click for runs
    if (!rows.length) { listBox.append(el('div', { class: 'note', text: 'No finished runs yet.' })); return; }
    const g = geom(W, Math.max(...rows.flatMap(r => [r.with[m.total] || 0, r.without[m.total] || 0])), single ? 20 : 12);
    if (!tt) listBox.append(header(g));
    listBox.append(axis(g));
    for (const r of rows) {
      const t = tpls.find(x => x.id === r.id) || {};
      const bars = ['without', 'with'].map(arm => ({ arm, explore: r[arm][m.explore], total: r[arm][m.total],
        tips: tipsFor(m, `${r.id} · ${ARM[arm]}`, r[arm][m.explore], r[arm][m.total]) }));
      const task = el('div', { class: 'task' + (openTasks.has(r.id) ? ' open' : '') });
      const row = el('div', { class: 'row', role: 'button', tabindex: '0', 'aria-expanded': String(openTasks.has(r.id)) });
      row.append(block(g, bars, { label: r.id, chevron: true, gap: 4,
        deltas: [change(r.with[m.explore], r.without[m.explore]), change(r.with[m.total], r.without[m.total])], aria: r.id }));
      const panel = el('div', { class: 'panel' });
      const toggle = () => {
        const open = !task.classList.contains('open');
        task.classList.toggle('open', open); row.setAttribute('aria-expanded', String(open));
        if (open) { openTasks.add(r.id); fillPanel(panel, t, W); } else openTasks.delete(r.id);
      };
      row.onclick = toggle;
      row.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); } };
      task.append(row, panel);
      if (openTasks.has(r.id)) fillPanel(panel, t, W);
      listBox.append(task);
    }
  }
  const openTasks = new Set();
  let firstDraw = true;

  function fillPanel(panel, t, W) {
    panel.textContent = '';
    const m = MODES[mode];
    if (t.prompt) panel.append(el('div', { class: 'prompt', text: t.prompt }));
    const rs = (D.runs || []).filter(r => r.template === t.id && r.status === 'ok')
      .sort((a, b) => a.arm === b.arm ? a.seed - b.seed : a.arm === 'without' ? -1 : 1);
    if (!rs.length) { panel.append(el('div', { class: 'note', text: 'No finished runs.' })); return; }
    if (rs.filter(r => r.arm === 'with').length <= 1 && rs.filter(r => r.arm === 'without').length <= 1) return;
    const g = geom(W, Math.max(...rs.map(r => r[m.total] || 0)), 10);
    const bars = rs.map(r => {
      const who = `${ARM[r.arm]} · run ${r.seed}`;
      const extra = [r.explore_calls != null ? r.explore_calls + ' calls' : null,
        r.explore_end ? 'until ' + r.explore_end : null].filter(Boolean).join(' · ');
      return { arm: r.arm, name: (r.arm === 'with' ? 'With' : 'Without') + ' ' + r.seed, nameClass: 'head',
        explore: r[m.explore], total: r[m.total], tips: tipsFor(m, who, r[m.explore], r[m.total], extra) };
    });
    panel.append(block(g, bars, { pad: 12, gap: 6, aria: 'Runs of ' + t.id }), axis(g));
  }

  // Details on demand
  const det = (title, ...kids) => el('details', {}, el('summary', { text: title }), ...kids);
  const GROUPS = [['Task cost', 'cost_usd', usd], ['Task time', 'wall_s', dur], ['Exploration cost', 'explore_cost_usd', usd], ['Exploration time', 'explore_s', dur]];
  const cells = (w, wo, fmt) => {
    const c = change(w, wo);
    return [el('td', { class: 'n g', text: fmt(wo) }), el('td', { class: 'n', text: fmt(w) }),
            el('td', { class: 'n' }, el('b', { text: c == null ? '–' : pct(c) }))];
  };
  const tb = el('table');
  tb.append(el('thead', {},
    el('tr', {}, el('th', { rowspan: '2', text: 'Task' }),
      ...GROUPS.map(([label]) => el('th', { colspan: '3', class: 'grp g', text: label }))),
    el('tr', {}, ...GROUPS.flatMap(() => ['Without', 'With', 'Δ'].map((h, i) => el('th', { class: 'n' + (i ? '' : ' g'), text: h }))))));
  const body = el('tbody');
  for (const r of S.rows) {
    body.append(el('tr', {}, el('td', { text: r.id }),
      ...GROUPS.flatMap(([, k, fmt]) => cells(r.with[k], r.without[k], fmt))));
  }
  if (S.rows.length > 1) body.append(el('tr', { class: 'sum' }, el('td', { text: 'All tasks' }),
    ...GROUPS.flatMap(([, k, fmt]) => T[k] ? cells(T[k].with, T[k].without, fmt) : cells(null, null, fmt))));
  tb.append(body);
  app.append(det('Numbers', el('div', { class: 'scroll' }, tb)));

  const rt = el('table');
  rt.append(el('thead', {}, el('tr', {}, ...['Task', 'Arm', 'Run', 'Status', 'Exploration', 'Task time', 'Task cost', 'Calls', 'Subagent calls', 'Warm read']
    .map((h, i) => el('th', { class: i > 3 ? 'n' : null, text: h })))));
  const rb = el('tbody');
  for (const r of (D.runs || []).slice().sort((a, b) => (a.template + a.arm + a.seed).localeCompare(b.template + b.arm + b.seed))) {
    rb.append(el('tr', {}, el('td', { text: r.template }), el('td', { text: r.arm }), el('td', { text: String(r.seed) }),
      el('td', { class: r.status === 'ok' ? null : 'st-fail', text: r.status + (r.error ? ': ' + r.error.slice(0, 120) : '') }),
      el('td', { class: 'n', text: dur(r.explore_s) }), el('td', { class: 'n', text: dur(r.wall_s) }),
      el('td', { class: 'n', text: usd(r.cost_usd) }), el('td', { class: 'n', text: String(r.tool_calls ?? '–') }),
      el('td', { class: r.subagent_calls ? 'n st-warn' : 'n', text: r.subagent_calls ? String(r.subagent_calls) : '–' }),
      el('td', { class: 'n', text: kt(r.first_call_cache_read) })));
  }
  rt.append(rb);
  app.append(det('Runs', el('div', { class: 'scroll' }, rt)));

  const ans = det('Answers');
  for (const t of tpls) {
    const q = el('div', { class: 'q' }, el('div', { class: 'qh', text: t.id }));
    if (t.prompt) q.append(el('div', { class: 'qp', text: t.prompt }));
    const rs = (D.runs || []).filter(r => r.template === t.id)
      .sort((a, b) => a.arm === b.arm ? a.seed - b.seed : a.arm === 'without' ? -1 : 1);
    for (const r of rs) q.append(el('div', { class: 'ans' },
      el('div', { class: 'h', text: `${ARM[r.arm]} · run ${r.seed}` }),
      el('pre', { text: r.answer || '(no answer)' })));
    ans.append(q);
  }
  app.append(ans);

  const ct = el('table');
  ct.append(el('thead', {}, el('tr', {}, ...['Task', 'Check', 'Result', 'Detail'].map(h => el('th', { text: h })))));
  const cb = el('tbody');
  const shown = new Set();
  for (const rec of checks) for (const c of rec.checks || []) {
    const shared = c.name !== 'search', key = c.name + '\u0000' + c.detail;
    if (shared && shown.has(key)) continue;
    if (shared) shown.add(key);
    cb.append(el('tr', {}, el('td', { text: shared ? 'Repository' : rec.template }), el('td', { text: c.name }),
      el('td', { class: 'st-' + c.status, text: c.status }), el('td', { text: c.detail })));
  }
  ct.append(cb);
  app.append(det('Repository checks', el('div', { class: 'scroll' }, ct)));


  draw();
  let rz; window.addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(draw, 120); });
})();
</script>
</body>
</html>
"""


# --- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="poc-air-context.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def repo_opts(p):
        p.add_argument("templates", help="templates JSON file: the tasks")
        p.add_argument("--repo", required=True, help="the repository: git URL or local clone (a clone lends only its "
                                                     "objects; the checkout gets none of its refs or edits)")
        p.add_argument("--revision", help="sha, branch or tag (default: head of the default branch)")
        p.add_argument("--home", help=f"PoC home: holds the checkouts and the in-progress locks (default ${HOME_ENV}, "
                                     f"else {DEFAULT_HOME})")
        p.add_argument("--fetch-depth", type=int, default=1, help="history depth for remote fetches; 0 = full (default 1)")
        p.add_argument("--no-index", action="store_true", help="fail instead of indexing a revision that has no index")
        p.add_argument("--index-timeout", type=float, default=4 * 3600, help="seconds to wait for indexing (default 4 h)")

    pc = sub.add_parser("check", help="repository criteria; indexes and pins each revision")
    repo_opts(pc)
    pc.add_argument("--out", help="also write checks.json and check.log into this directory")

    pr = sub.add_parser("run", help="check, then run both arms per template and write a report")
    repo_opts(pr)
    pr.add_argument("--agent", choices=sorted(AGENTS), default="claude", help="agent CLI (default claude)")
    pr.add_argument("--model", help="model id; default: the agent's configured model")
    pr.add_argument("--effort", help="reasoning effort (claude: low|medium|high|xhigh|max; codex: low|medium|high|xhigh)")
    pr.add_argument("--runs", type=int, default=1, help="runs per template and arm, arm order alternating (default 1)")
    pr.add_argument("--arms", default="with,without", help="which arms to run (default with,without)")
    pr.add_argument("--timeout", type=float, default=1800, help="seconds per session before it is killed (default 1800)")
    pr.add_argument("--no-warmup", action="store_true", help="skip the warm-up session: measure cold starts")
    pr.add_argument("--subagents", action="store_true",
                    help="let the agent start subagents (off by default: whether it starts them is random, and one "
                         "run that does outweighs the rest)")
    pr.add_argument("--setup", default="", help="extra flags for `jbcontext setup-agent` in the with arm (default: --auto)")
    pr.add_argument("--prices", help="JSON {model: [input, cache_read, cache_write, output]} USD per 1M tokens")
    pr.add_argument("--out", help="results directory (default ./poc-results/<repo>-<agent>-<model>[-<effort>], so the "
                                  "same command keeps the finished runs that still match)")
    pr.add_argument("--fresh", action="store_true",
                    help="start a new timestamped results directory instead of reusing earlier runs")
    pr.add_argument("--keep-going", action="store_true", help="run the templates that pass the checks even if others fail")
    pr.add_argument("--no-open", action="store_true", help="don't open the report in the browser at the end")
    pr.add_argument("--live", action="store_true",
                    help="print each session's steps and tool calls as they happen (default: one line per run)")

    pk = sub.add_parser("cleanup", help="remove the checkouts, revision pins and leftovers check and run created "
                                        "(results and snapshots stay)")
    pk.add_argument("--home", help=f"also clean this PoC home (default ${HOME_ENV}, else {DEFAULT_HOME}); homes "
                                   "used before are cleaned anyway")
    pk.add_argument("--repo", help="only this repository's checkouts: git URL or local clone")
    pk.add_argument("--revision", help="only this revision: a sha (7+ characters) or the branch or tag it was checked out as")
    pk.add_argument("--results", action="append", default=[],
                    help="a results directory to remove helper folders (.bin, .air-context) from, besides those under "
                         "./poc-results; repeatable")
    pk.add_argument("--dry-run", action="store_true", help="list what would be removed and stop")
    pk.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")

    pp = sub.add_parser("report", help="rebuild report.html from a results directory")
    pp.add_argument("results", help="results directory written by `run`")
    pp.add_argument("-o", "--output", help="report path (default <results>/report.html)")
    pp.add_argument("--reparse", action="store_true", help="re-derive run metrics from the saved event streams first")
    pp.add_argument("--templates", help="with --reparse: take each template's expected_files from this file "
                                        "(to correct a gold list after the run)")
    pp.add_argument("--no-open", action="store_true", help="don't open the report in the browser")

    if IS_WIN:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError):
                pass
    args = ap.parse_args(argv)
    if getattr(args, "runs", 1) < 1:
        ap.error("--runs must be at least 1")
    try:
        return {"check": cmd_check, "run": cmd_run, "report": cmd_report, "cleanup": cmd_cleanup}[args.cmd](args)
    except Fail as e:
        detail("traceback:\n" + indent(traceback.format_exc()))
        log(f"ERROR: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
