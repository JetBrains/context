#!/usr/bin/env python3
"""1:1 local-lab mirror of SearchResultFormatter.kt Phase 1 Cuts + UpdateChecker suppression.

Wraps the installed native `jbcontext_binary` (0.9.21.1593):
- Forwards all non-`search` subcommands (and `--json-output` / `--renderer` / `--agentic` searches)
  directly to the real binary via `os.execv`.
- For standard `jbcontext search ...`, invokes the real binary with `--json-output` so embeddings,
  local index, and reranker scores are 100% identical, then applies the exact Phase 1 Cut formatter
  implemented in `jetbrains-ai-platform`'s `SearchResultFormatter.kt`:
    1. Per-file snippet deduplication (max 1 snippet per file, highest-scoring non-stub chunk).
    2. Demote <= 3 non-blank-line signature stubs out of the snippet zone into bare paths.
    3. Evict test files out of the snippet zone into a compact `Related tests:` footer (cap 5),
       with fallback to test snippets only when zero production/config results exist.
    4. Evict testData / fixtures / PSI tree dumps out of snippets and collapse repeated fixture
       directories into a compact `Related test data:` section (cap 2 lines).
    5. Cap primary displayed files at 15 (5 snippets + up to 10 bare paths) with omitted count.
    6. Drop `Content:` framing line and non-TTY `Update ... available` stderr notice.
"""

from __future__ import annotations

import json
import os
import pwd
import re
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Any


def _default_real_bin() -> str:
    env_bin = os.environ.get("JBCONTEXT_REAL_BIN")
    if env_bin:
        return env_bin
    for home in (Path.home(), Path(pwd.getpwuid(os.getuid()).pw_dir)):
        cand = home / ".jbcontext" / "versions" / "0.9.21.1593" / "jbcontext_binary"
        if cand.is_file():
            return str(cand)
    return str(Path(pwd.getpwuid(os.getuid()).pw_dir) / ".jbcontext" / "bin" / "jbcontext_binary")


REAL_BIN = _default_real_bin()

HYBRID_CONTENT_MAX_LENGTH = 750
MAX_SNIPPETS_DEFAULT = 5
MAX_ITEMS_DEFAULT = 50
MAX_HYBRID_PRIMARY_ITEMS = 15
MAX_RELATED_TESTS = 5
MAX_TESTDATA_LINES = 2
MAX_STUB_NON_BLANK_LINES = 3
FILENAME_THRESHOLD = 0.3
SNIPPET_THRESHOLD_DEFAULT = 0.7

TEST_DATA_PATH_MARKERS = (
    "/testdata/",
    "/test-data/",
    "/fixtures/",
    "/snapshots/",
    "/expected/",
    "/src/test/resources/",
    "/src/jvmtest/resources/",
    "/src/commontest/resources/",
    "/src/jstest/resources/",
    "/src/nativetest/resources/",
    "/src/androidtest/resources/",
)

TEST_DIR_SEGMENTS = frozenset(
    {
        "test",
        "tests",
        "testsrc",
        "jvmtest",
        "commontest",
        "jstest",
        "nativetest",
        "androidtest",
        "unittest",
        "integrationtest",
        "testfixtures",
    }
)

TEST_STEM_SUFFIXES = (
    "test",
    "tests",
    "testbase",
    "spec",
    "specs",
    "_test",
    "_spec",
)


def classify_result(path: str, content: str | None) -> str:
    raw_path = (path or "").replace("\\", "/")
    lower_path = raw_path.lower()
    padded_path = "/" + lower_path

    if any(m in padded_path for m in TEST_DATA_PATH_MARKERS) or lower_path.endswith(".psi"):
        return "TEST_DATA"
    if content and sum(1 for ln in content.splitlines() if "PsiElement(" in ln) >= 3:
        return "TEST_DATA"

    segments = lower_path.split("/")
    if any(seg in TEST_DIR_SEGMENTS for seg in segments):
        return "TEST"

    file_name = segments[-1] if segments else ""
    if ".test." in file_name or ".spec." in file_name:
        return "TEST"
    stem = file_name.rsplit(".", 1)[0] if "." in file_name else file_name
    if stem.startswith("test_") or any(stem.endswith(suf) for suf in TEST_STEM_SUFFIXES):
        return "TEST"

    return "PROD"


def is_signature_stub(content: str | None) -> bool:
    if not content or not content.strip():
        return True
    non_blank = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if len(non_blank) <= MAX_STUB_NON_BLANK_LINES:
        return True
    if all(ln.startswith(("package ", "import ", "//")) for ln in non_blank):
        return True
    return False


def truncate_content(content: str, max_length: int) -> str:
    if len(content) <= max_length:
        return content
    last_nl = content.rfind("\n", 0, max_length + 1)
    cut_point = last_nl if last_nl > 0 else max_length
    return content[:cut_point] + "..."


def format_hybrid_snippet(position: int, path: str, content: str | None, start_line: int | None) -> str:
    lines_out = [f"{position}. File: {path}"]
    if content is not None:
        truncated = truncate_content(content, HYBRID_CONTENT_MAX_LENGTH)
        base_line = start_line if start_line is not None else 1
        for i, ln in enumerate(truncated.split("\n")):
            lines_out.append(f"    {str(base_line + i).rjust(4)}| {ln}")
    return "\n".join(lines_out).rstrip()


def format_phase1_cut(
    results: list[dict[str, Any]],
    *,
    top_k: int = MAX_ITEMS_DEFAULT,
    max_snippets: int = MAX_SNIPPETS_DEFAULT,
    snippet_threshold: float = SNIPPET_THRESHOLD_DEFAULT,
) -> str:
    max_items = max(0, top_k)
    max_full = min(max(0, max_snippets), max_items)

    parsed: list[dict[str, Any]] = []
    for item in results:
        rr = item.get("result") or {}
        sp = rr.get("sourcePosition") or {}
        st = rr.get("scoredText") or {}
        score = float(st.get("similarity") or 0.0)
        if score <= FILENAME_THRESHOLD:
            continue
        path = str(sp.get("relativePath") or "")
        content = item.get("content")
        start_line = item.get("contentStartLine")
        parsed.append(
            {
                "path": path,
                "score": score,
                "content": content,
                "start_line": int(start_line) if start_line is not None else 1,
                "role": classify_result(path, content),
            }
        )

    prod_results = [r for r in parsed if r["role"] == "PROD"]
    test_results = [r for r in parsed if r["role"] == "TEST"]
    testdata_results = [r for r in parsed if r["role"] == "TEST_DATA"]

    using_test_fallback = len(prod_results) == 0
    primary_pool = test_results if using_test_fallback else prod_results

    relevant_snippets: list[dict[str, Any]] = []
    snippet_paths: set[str] = set()
    for r in primary_pool:
        if len(relevant_snippets) >= max_full:
            break
        if r["score"] > snippet_threshold and not is_signature_stub(r["content"]):
            if r["path"] not in snippet_paths:
                snippet_paths.add(r["path"])
                relevant_snippets.append(r)

    all_primary_filenames: list[dict[str, Any]] = []
    seen_primary: set[str] = set(snippet_paths)
    for r in primary_pool:
        if r["path"] not in seen_primary:
            seen_primary.add(r["path"])
            all_primary_filenames.append(r)

    max_primary_display = min(max_items, MAX_HYBRID_PRIMARY_ITEMS)
    remaining_slots = max(0, max_primary_display - len(relevant_snippets))
    shown_filenames = all_primary_filenames[:remaining_slots]
    omitted_primary = max(0, len(all_primary_filenames) - len(shown_filenames))

    blocks: list[str] = []
    pos = 1
    for r in relevant_snippets:
        blocks.append(format_hybrid_snippet(pos, r["path"], r["content"], r["start_line"]))
        pos += 1
    for r in shown_filenames:
        blocks.append(f"{pos}. File: {r['path']}")
        pos += 1
    if omitted_primary > 0:
        blocks.append(f"(+{omitted_primary} lower-score matches omitted)")

    if not using_test_fallback and test_results and max_items > 0:
        unique_tests: list[str] = []
        seen_t: set[str] = set()
        for r in test_results:
            if r["path"] not in seen_t:
                seen_t.add(r["path"])
                unique_tests.append(r["path"])
        shown_tests = unique_tests[:MAX_RELATED_TESTS]
        header = (
            f"Related tests (showing {len(shown_tests)} of {len(unique_tests)}):"
            if len(unique_tests) > len(shown_tests)
            else "Related tests:"
        )
        blocks.append("\n".join([header] + [f"- {p}" for p in shown_tests]))

    if testdata_results and max_items > 0:
        unique_td: list[str] = []
        seen_td: set[str] = set()
        for r in testdata_results:
            if r["path"] not in seen_td:
                seen_td.add(r["path"])
                unique_td.append(r["path"])
        grouped: OrderedDict[str, list[str]] = OrderedDict()
        for p in unique_td:
            parent = p.rsplit("/", 1)[0] if "/" in p else ""
            grouped.setdefault(parent, []).append(p)
        entries: list[str] = []
        for parent, items in grouped.items():
            if len(items) >= 2 and parent:
                entries.append(f"- {parent}/ ({len(items)} test data files)")
            else:
                entries.append(f"- {items[0]}")
        shown_td = entries[:MAX_TESTDATA_LINES]
        header = (
            f"Related test data (showing {len(shown_td)} of {len(entries)}):"
            if len(entries) > len(shown_td)
            else "Related test data:"
        )
        blocks.append("\n".join([header] + shown_td))

    return "\n\n".join(blocks)


def _extract_limit(args: list[str]) -> int:
    for i, a in enumerate(args):
        if a == "--limit" and i + 1 < len(args):
            try:
                return int(args[i + 1])
            except ValueError:
                pass
        elif a.startswith("--limit="):
            try:
                return int(a.split("=", 1)[1])
            except ValueError:
                pass
    env_top_k = os.environ.get("TOP_K")
    if env_top_k:
        try:
            return int(env_top_k)
        except ValueError:
            pass
    return MAX_ITEMS_DEFAULT


def _filter_stderr(stderr: str) -> str:
    if not stderr:
        return ""
    kept = [
        ln
        for ln in stderr.splitlines(keepends=True)
        if not re.match(r"^Update \S+ available\b", ln.strip())
    ]
    return "".join(kept)


def main() -> int:
    args = sys.argv[1:]
    # Only intercept plain `jbcontext search ...` in default HYBRID mode.
    if (
        not args
        or args[0] != "search"
        or any(
            a in ("--json-output", "--agentic", "--help", "-h", "--renderer")
            or a.startswith("--renderer=")
            for a in args[1:]
        )
    ):
        os.execv(REAL_BIN, [REAL_BIN, *args])

    search_args = args[1:]
    top_k = _extract_limit(search_args)
    snip_thresh = SNIPPET_THRESHOLD_DEFAULT
    env_st = os.environ.get("JBCONTEXT_SEARCH_SNIPPET_THRESHOLD")
    if env_st:
        try:
            snip_thresh = float(env_st)
        except ValueError:
            pass

    proc = subprocess.run(
        [REAL_BIN, "search", "--json-output", *search_args],
        capture_output=True,
        text=True,
    )
    filtered_err = _filter_stderr(proc.stderr)
    if proc.returncode != 0:
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if filtered_err:
            sys.stderr.write(filtered_err)
        return proc.returncode

    raw_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    parsed_events: list[dict[str, Any]] = []
    for ln in raw_lines:
        try:
            parsed_events.append(json.loads(ln))
        except json.JSONDecodeError:
            # Unexpected non-JSON output: pass through transparently.
            sys.stdout.write(proc.stdout)
            if filtered_err:
                sys.stderr.write(filtered_err)
            return 0

    if not parsed_events:
        print("No relevant results found. Try rephrasing your query.")
        return 0

    if len(parsed_events) == 1:
        ev = parsed_events[0]
        rev = str(ev.get("revision") or "").strip()
        if rev:
            print(f"Searched revision: {rev[:7]}\n")
        formatted = format_phase1_cut(
            ev.get("results") or [],
            top_k=top_k,
            snippet_threshold=snip_thresh,
        )
        if not formatted.strip():
            print("No relevant results found. Try rephrasing your query.")
        else:
            print(formatted)
    else:
        sections: list[str] = []
        for ev in parsed_events:
            formatted = format_phase1_cut(
                ev.get("results") or [],
                top_k=top_k,
                snippet_threshold=snip_thresh,
            )
            if formatted.strip():
                sections.append(formatted)
        if not sections:
            print("No relevant results found. Try rephrasing your query.")
        else:
            print("\n\n---\n\n".join(sections))

    if filtered_err:
        sys.stderr.write(filtered_err)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
