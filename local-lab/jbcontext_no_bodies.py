#!/usr/bin/env python3
"""Body-less (entity/line-range index) jbcontext search formatter for local-lab experiments.

Builds on Phase 1 Cuts (per-file deduplication, test eviction to Related tests, testData collapse,
15-file primary cap, UpdateChecker stderr suppression), but removes code snippet bodies entirely.
Instead, resolves each matched chunk against the local file on disk to report:
  - Total file line count `(NL)` so the agent knows whether to read whole file vs. slice
  - Enclosing type + declaration signature (single-line)
  - Full enclosing entity body line range `Lstart-end` (or merged chunk span) so the agent can
    batch-read exact bodies in one turn.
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

MAX_ITEMS_DEFAULT = 50
MAX_PRIMARY_FILES = 15
MAX_SPANS_PER_FILE = 4
MAX_RELATED_TESTS = 5
MAX_TEST_SPANS = 2
MAX_TESTDATA_LINES = 2
FILENAME_THRESHOLD = 0.3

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

BRACE_EXTS = frozenset(
    {
        ".kt",
        ".kts",
        ".java",
        ".scala",
        ".groovy",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".go",
        ".rs",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cs",
        ".swift",
    }
)

TYPE_DECL_RE = re.compile(
    r"^(?:(?:public|private|protected|internal|abstract|final|sealed|open|data|value|inline|enum|annotation|static|export|default|declare)\s+)*"
    r"(?:class|interface|object|enum\s+class|record|struct|trait|companion\s+object)\b"
)

CALLABLE_DECL_RE = re.compile(
    r"^(?:(?:public|private|protected|internal|override|open|final|abstract|static|suspend|inline|tailrec|operator|infix|external|actual|expect|synchronized|async|export|default)\s+)*"
    r"(?:fun|def|function|fn|func|constructor|init\b|get\s*\(|set\s*\()"
)

PROP_DECL_RE = re.compile(
    r"^(?:(?:public|private|protected|internal|override|open|final|abstract|static|const|lateinit|export|default)\s+)*"
    r"(?:val|var)\b"
)

JAVA_METHOD_RE = re.compile(
    r"^(?:(?:public|private|protected|static|final|abstract|synchronized|native|default)\s+)+"
    r"(?:<[^>]+>\s+)?[\w<>\[\], ?]+\s+[a-zA-Z_]\w*\s*\("
)

YAML_KEY_RE = re.compile(r"^(\s*)(?:-\s+)?([A-Za-z0-9_.\-/]+)\s*:\s*(.*)$")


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


def _is_package_or_import_chunk(content: str | None) -> bool:
    if not content or not content.strip():
        return True
    non_blank = [ln.strip() for ln in content.splitlines() if ln.strip()]
    return all(ln.startswith(("package ", "import ", "//", "/*", "*")) for ln in non_blank)


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _strip_strings_and_line_comment(line: str) -> str:
    """Roughly strip quoted strings and // comments for brace/paren counting."""
    out: list[str] = []
    i = 0
    n = len(line)
    in_quote: str | None = None
    while i < n:
        ch = line[i]
        if in_quote:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch == "/" and i + 1 < n and line[i + 1] == "/":
            break
        if ch in ('"', "'", "`"):
            in_quote = ch
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _is_callable_decl(stripped: str) -> bool:
    if not stripped or stripped.startswith(("//", "/*", "*", "@", "return ", "if ", "if(", "for ", "for(", "while ", "while(", "when ", "when(", "switch ", "try ", "catch ", "else")):
        return False
    return bool(CALLABLE_DECL_RE.match(stripped) or JAVA_METHOD_RE.match(stripped))


def _is_decl_line(stripped: str) -> bool:
    if not stripped or stripped.startswith(("//", "/*", "*", "@", "return ", "if ", "if(", "for ", "for(", "while ", "while(", "when ", "when(", "switch ", "try ", "catch ", "else")):
        return False
    return bool(TYPE_DECL_RE.match(stripped) or _is_callable_decl(stripped) or PROP_DECL_RE.match(stripped))


def _extract_type_name(stripped: str) -> str:
    m = re.search(r"\b(?:companion\s+object|(?:enum\s+)?class|interface|object|record|struct|trait)\s+([A-Za-z_]\w*)?", stripped)
    if not m:
        return stripped[:60]
    if stripped.startswith("companion object") or "companion object" in m.group(0):
        return f"companion object {m.group(1)}".strip() if m.group(1) else "companion object"
    return m.group(1) or m.group(0)


def _collapse_signature(lines: list[str], decl_idx: int, max_len: int = 105) -> str:
    """Collapse a potentially multi-line declaration header onto one readable line."""
    parts: list[str] = []
    n = len(lines)
    paren_depth = 0
    is_prop = bool(PROP_DECL_RE.match(lines[decl_idx].strip()))
    for j in range(decl_idx, min(n, decl_idx + 8)):
        s = lines[j].strip()
        if not s:
            break
        if j > decl_idx and parts and paren_depth <= 0 and not s.startswith((":", "where ", "throws ", "->")):
            break
        parts.append(s)
        clean = _strip_strings_and_line_comment(s)
        # For properties like `val allowed: Set<Country> = listOf(`, stop after first line once `=` appears
        if is_prop and "=" in clean:
            break
        paren_depth += clean.count("(") - clean.count(")")
        if "{" in clean:
            break
        if paren_depth <= 0 and (clean.endswith("=") or "=" in clean or clean.endswith(";") or clean.endswith(":")):
            break
    joined = re.sub(r"\s+", " ", " ".join(parts)).strip()
    joined = re.sub(r"\s*\{\s*$", "", joined)
    if len(joined) > max_len:
        joined = joined[: max_len - 3].rstrip() + "..."
    return joined


def _find_brace_block_end(lines: list[str], decl_idx: int, fallback_end_idx: int) -> int:
    """Find 0-based inclusive end line of a brace- or paren-delimited declaration."""
    n = len(lines)
    brace_depth = 0
    seen_brace = False
    paren_depth = 0
    seen_paren_after_eq = False
    decl_indent = _indent_of(lines[decl_idx])
    seen_eq = False

    for j in range(decl_idx, min(n, decl_idx + 400)):
        clean = _strip_strings_and_line_comment(lines[j])
        if "=" in clean and not seen_brace:
            seen_eq = True
        for ch in clean:
            if ch == "{":
                brace_depth += 1
                seen_brace = True
            elif ch == "}":
                brace_depth -= 1
                if seen_brace and brace_depth <= 0:
                    return j
            elif seen_eq and not seen_brace:
                if ch == "(":
                    paren_depth += 1
                    seen_paren_after_eq = True
                elif ch == ")":
                    paren_depth -= 1
        if seen_eq and not seen_brace and seen_paren_after_eq and paren_depth <= 0:
            # Handle chained calls like `listOf(...).toSet()`
            if j + 1 < n and lines[j + 1].lstrip().startswith("."):
                continue
            return j
        if not seen_brace and not seen_paren_after_eq and j > decl_idx:
            # Single-line or abstract declaration ended with ; or next sibling at <= indent
            prev_clean = _strip_strings_and_line_comment(lines[j - 1]).strip()
            if prev_clean.endswith(";"):
                return j - 1
            cur_s = lines[j].strip()
            if cur_s and _indent_of(lines[j]) <= decl_indent and (_is_decl_line(cur_s) or cur_s.startswith("@")):
                return j - 1
    return max(decl_idx, min(fallback_end_idx, n - 1))


def _find_python_block_end(lines: list[str], decl_idx: int, fallback_end_idx: int) -> int:
    n = len(lines)
    decl_indent = _indent_of(lines[decl_idx])
    last_non_blank = decl_idx
    for j in range(decl_idx + 1, min(n, decl_idx + 400)):
        s = lines[j].strip()
        if not s or s.startswith("#"):
            continue
        if _indent_of(lines[j]) <= decl_indent:
            return last_non_blank
        last_non_blank = j
    return max(last_non_blank, min(fallback_end_idx, n - 1))


def _find_yaml_block_end(lines: list[str], key_idx: int, fallback_end_idx: int) -> int:
    n = len(lines)
    key_indent = _indent_of(lines[key_idx])
    last_non_blank = key_idx
    for j in range(key_idx + 1, min(n, key_idx + 200)):
        s = lines[j].strip()
        if not s or s.startswith("#"):
            continue
        ind = _indent_of(lines[j])
        if ind < key_indent or (ind == key_indent and not s.startswith("-")):
            return last_non_blank
        if ind == key_indent and lines[key_idx].lstrip().startswith("-") and s.startswith("-"):
            return last_non_blank
        last_non_blank = j
    return max(last_non_blank, min(fallback_end_idx, n - 1))


def _resolve_entity_span(
    rel_path: str,
    file_lines: list[str] | None,
    chunk_start: int,
    chunk_end: int,
    chunk_content: str | None,
) -> tuple[int, int, str]:
    """Return `(entity_start_1b, entity_end_1b, label)` for a matched chunk."""
    ext = Path(rel_path).suffix.lower()
    if not file_lines:
        first = next((ln.strip() for ln in (chunk_content or "").splitlines() if ln.strip()), "")
        return chunk_start, chunk_end, first[:100]

    n = len(file_lines)
    s_idx = max(0, min(chunk_start - 1, n - 1))
    e_idx = max(s_idx, min(chunk_end - 1, n - 1))

    # YAML / workflow files
    if ext in (".yml", ".yaml"):
        # Find nearest key at or inside start of chunk, else scan up
        target_idx = None
        for j in range(s_idx, min(e_idx + 1, s_idx + 4)):
            st = file_lines[j].strip()
            if st and not st.startswith("#") and YAML_KEY_RE.match(file_lines[j]):
                target_idx = j
                break
        if target_idx is None:
            for j in range(s_idx, max(-1, s_idx - 40), -1):
                if YAML_KEY_RE.match(file_lines[j]):
                    target_idx = j
                    break
        if target_idx is not None:
            end_idx = _find_yaml_block_end(file_lines, target_idx, e_idx)
            # Build breadcrumb of parent keys
            cur_ind = _indent_of(file_lines[target_idx])
            crumbs = [file_lines[target_idx].strip()[:80]]
            for j in range(target_idx - 1, max(-1, target_idx - 80), -1):
                m = YAML_KEY_RE.match(file_lines[j])
                if m and _indent_of(file_lines[j]) < cur_ind:
                    crumbs.append(m.group(2))
                    cur_ind = _indent_of(file_lines[j])
                    if cur_ind == 0:
                        break
            label = " > ".join(reversed(crumbs))
            return target_idx + 1, max(end_idx + 1, chunk_end), label[:105]
        first = next((file_lines[j].strip() for j in range(s_idx, e_idx + 1) if file_lines[j].strip()), "")
        return chunk_start, chunk_end, first[:100]

    # Code files (brace-delimited or Python)
    is_brace = ext in BRACE_EXTS
    is_py = ext == ".py"

    def block_end_for(idx: int) -> int:
        return (
            _find_brace_block_end(file_lines, idx, e_idx)
            if is_brace
            else _find_python_block_end(file_lines, idx, e_idx)
        )

    def find_enclosing_callable(from_idx: int, max_ind: int) -> int | None:
        for j in range(from_idx - 1, max(-1, from_idx - 160), -1):
            st = file_lines[j].strip()
            if not st or st.startswith(("//", "/*", "*", "@")):
                continue
            ind = _indent_of(file_lines[j])
            if ind < max_ind and _is_callable_decl(st):
                if block_end_for(j) >= from_idx:
                    return j
            # Stop searching past an enclosing type boundary if strictly smaller indent
            if ind < max_ind and TYPE_DECL_RE.match(st) and block_end_for(j) >= from_idx:
                return None
        return None

    if is_brace or is_py:
        decl_idx: int | None = None
        # 1. Check if chunk starts with (annotations/comments +) a declaration within first 5 lines
        for j in range(s_idx, min(e_idx + 1, s_idx + 6)):
            st = file_lines[j].strip()
            if not st or st.startswith(("@", "//", "/*", "*", "/**")):
                continue
            if TYPE_DECL_RE.match(st) or _is_callable_decl(st):
                decl_idx = j
            elif PROP_DECL_RE.match(st):
                # Only use val/var if it is NOT a local variable inside an enclosing callable
                enc = find_enclosing_callable(j, _indent_of(file_lines[j]))
                decl_idx = enc if enc is not None else j
            break

        # 2. Otherwise scan upward for nearest enclosing callable, then enclosing prop/type
        if decl_idx is None:
            chunk_ind = 999
            for j in range(s_idx, min(e_idx + 1, s_idx + 6)):
                if file_lines[j].strip():
                    chunk_ind = _indent_of(file_lines[j])
                    break
            # First prefer an enclosing callable
            decl_idx = find_enclosing_callable(s_idx, chunk_ind + 1)
            if decl_idx is None:
                for j in range(s_idx - 1, max(-1, s_idx - 120), -1):
                    st = file_lines[j].strip()
                    if not st or st.startswith(("//", "/*", "*", "@")):
                        continue
                    if _is_decl_line(st) and _indent_of(file_lines[j]) <= chunk_ind:
                        if block_end_for(j) >= s_idx:
                            decl_idx = j
                            break

        if decl_idx is not None:
            decl_stripped = file_lines[decl_idx].strip()
            is_type_decl = bool(TYPE_DECL_RE.match(decl_stripped))
            sig = _collapse_signature(file_lines, decl_idx)

            ent_end_idx = block_end_for(decl_idx)
            if is_type_decl and (e_idx - s_idx) < 80 and (ent_end_idx - decl_idx) > 120:
                ent_start = s_idx + 1
                ent_end = e_idx + 1
            else:
                ent_start = decl_idx + 1
                ent_end = max(ent_end_idx + 1, e_idx + 1)

            # Find enclosing outer type name whose block genuinely covers decl_idx
            outer_type = ""
            if not is_type_decl:
                d_ind = _indent_of(file_lines[decl_idx])
                for j in range(decl_idx - 1, -1, -1):
                    st = file_lines[j].strip()
                    if st and _indent_of(file_lines[j]) < d_ind and TYPE_DECL_RE.match(st):
                        if block_end_for(j) >= decl_idx:
                            outer_type = _extract_type_name(st)
                            break

            label = f"{outer_type} > {sig}" if outer_type else sig
            if len(label) > 115:
                label = label[:112].rstrip() + "..."
            return ent_start, ent_end, label

    # Fallback: raw chunk range + first meaningful line
    first = ""
    for j in range(s_idx, e_idx + 1):
        st = file_lines[j].strip()
        if st and not st.startswith(("//", "/*", "*", "{", "}", "@")):
            first = st
            break
    if not first and s_idx < n:
        first = file_lines[s_idx].strip()
    return chunk_start, chunk_end, first[:100]


def _merge_file_spans(spans: list[dict[str, Any]], max_spans: int) -> tuple[list[dict[str, Any]], int]:
    """Deduplicate identical/overlapping entity spans within a single file without merging sibling functions."""
    # First collapse identical (start, end) spans, keeping highest score and richest label
    by_range: dict[tuple[int, int], dict[str, Any]] = {}
    for sp in spans:
        key = (sp["start"], sp["end"])
        if key not in by_range:
            by_range[key] = dict(sp)
        else:
            ex = by_range[key]
            ex["score"] = max(ex["score"], sp["score"])
            if len(sp["label"]) > len(ex["label"]):
                ex["label"] = sp["label"]

    items = list(by_range.values())

    # If a span strictly encloses one or more smaller specific member spans (`>` in label),
    # drop the broad wrapper span so Claude gets exact member line ranges.
    filtered: list[dict[str, Any]] = []
    for sp in items:
        has_specific_child = any(
            other is not sp
            and other["start"] >= sp["start"]
            and other["end"] <= sp["end"]
            and (other["end"] - other["start"]) < (sp["end"] - sp["start"])
            and (">" in other["label"] or _is_callable_decl(other["label"]))
            for other in items
        )
        if not has_specific_child:
            filtered.append(sp)
    if not filtered:
        filtered = items

    # Merge only strictly overlapping intervals (same entity or partial overlap), sorted by start line
    filtered.sort(key=lambda x: (x["start"], -(x["end"] - x["start"])))
    merged: list[dict[str, Any]] = []
    for sp in filtered:
        if merged and sp["start"] <= merged[-1]["end"]:
            prev = merged[-1]
            # Keep label of the higher-scoring or more specific span
            if sp["score"] > prev["score"] or (">" in sp["label"] and ">" not in prev["label"]):
                prev["label"] = sp["label"]
            prev["end"] = max(prev["end"], sp["end"])
            prev["score"] = max(prev["score"], sp["score"])
        else:
            merged.append(dict(sp))

    # Keep top max_spans by score, then order ascending by line number for clean batch reading
    top_spans = sorted(merged, key=lambda x: (-x["score"], x["start"]))[:max_spans]
    omitted = max(0, len(merged) - len(top_spans))
    top_spans.sort(key=lambda x: x["start"])
    return top_spans, omitted


def format_no_bodies(
    results: list[dict[str, Any]],
    *,
    project_root: Path | None = None,
    top_k: int = MAX_ITEMS_DEFAULT,
) -> str:
    max_items = max(0, top_k)
    if max_items == 0:
        return ""

    file_cache: dict[str, list[str] | None] = {}

    def get_file_lines(rel_path: str) -> list[str] | None:
        if rel_path in file_cache:
            return file_cache[rel_path]
        if project_root is not None and rel_path:
            p = project_root / rel_path
            if p.is_file():
                try:
                    file_cache[rel_path] = p.read_text(encoding="utf-8", errors="replace").splitlines()
                    return file_cache[rel_path]
                except OSError:
                    pass
        file_cache[rel_path] = None
        return None

    # Parse and group by file, preserving order of first (highest-scoring) appearance
    prod_files: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    test_files: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    testdata_paths: OrderedDict[str, None] = OrderedDict()

    for item in results:
        rr = item.get("result") or {}
        sp = rr.get("sourcePosition") or {}
        st = rr.get("scoredText") or {}
        score = float(st.get("similarity") or 0.0)
        if score <= FILENAME_THRESHOLD:
            continue
        path = str(sp.get("relativePath") or "")
        if not path:
            continue
        content = item.get("content")
        start_line = int(item.get("contentStartLine") or 1)
        n_chunk_lines = len(content.splitlines()) if content else 1
        end_line = start_line + max(0, n_chunk_lines - 1)
        role = classify_result(path, content)

        if role == "TEST_DATA":
            testdata_paths[path] = None
            continue

        entry = {
            "path": path,
            "score": score,
            "content": content,
            "start_line": start_line,
            "end_line": end_line,
            "is_pkg_import": _is_package_or_import_chunk(content),
        }
        if role == "TEST":
            test_files.setdefault(path, []).append(entry)
        else:
            prod_files.setdefault(path, []).append(entry)

    using_test_fallback = len(prod_files) == 0
    primary_map = test_files if using_test_fallback else prod_files

    primary_list = list(primary_map.items())
    max_primary = min(max_items, MAX_PRIMARY_FILES)
    shown_primary = primary_list[:max_primary]
    omitted_primary = max(0, len(primary_list) - len(shown_primary))

    def build_spans_for_file(rel_path: str, chunks: list[dict[str, Any]], max_spans: int) -> tuple[int | None, list[dict[str, Any]], int]:
        flines = get_file_lines(rel_path)
        total_lines = len(flines) if flines is not None else None
        # Filter out pure package/import chunks if file has real code chunks
        real_chunks = [c for c in chunks if not c["is_pkg_import"]] or chunks
        resolved_spans: list[dict[str, Any]] = []
        for c in real_chunks:
            es, ee, lbl = _resolve_entity_span(rel_path, flines, c["start_line"], c["end_line"], c["content"])
            resolved_spans.append({"start": es, "end": ee, "label": lbl, "score": c["score"]})
        merged, omitted = _merge_file_spans(resolved_spans, max_spans)
        return total_lines, merged, omitted

    blocks: list[str] = []
    for pos, (rel_path, chunks) in enumerate(shown_primary, 1):
        total_lines, spans, omitted_sp = build_spans_for_file(rel_path, chunks, MAX_SPANS_PER_FILE)
        size_tag = f" ({total_lines}L)" if total_lines is not None else ""
        lines_out = [f"{pos}. File: {rel_path}{size_tag}"]
        for sp in spans:
            rng = f"L{sp['start']}-{sp['end']}" if sp["end"] > sp["start"] else f"L{sp['start']}"
            if sp["label"]:
                lines_out.append(f"   {rng}: {sp['label']}")
            else:
                lines_out.append(f"   {rng}")
        if omitted_sp > 0:
            lines_out.append(f"   (+{omitted_sp} more matched spans)")
        blocks.append("\n".join(lines_out))

    if omitted_primary > 0:
        blocks.append(f"(+{omitted_primary} lower-score files omitted)")

    if not using_test_fallback and test_files:
        test_list = list(test_files.items())
        shown_tests = test_list[:MAX_RELATED_TESTS]
        header = (
            f"Related tests (showing {len(shown_tests)} of {len(test_list)}):"
            if len(test_list) > len(shown_tests)
            else "Related tests:"
        )
        tlines = [header]
        for rel_path, chunks in shown_tests:
            total_lines, spans, _ = build_spans_for_file(rel_path, chunks, MAX_TEST_SPANS)
            size_tag = f" ({total_lines}L)" if total_lines is not None else ""
            span_str = ", ".join(
                f"L{sp['start']}-{sp['end']}" if sp["end"] > sp["start"] else f"L{sp['start']}"
                for sp in spans
            )
            if span_str:
                tlines.append(f"- {rel_path}{size_tag} [{span_str}]")
            else:
                tlines.append(f"- {rel_path}{size_tag}")
        blocks.append("\n".join(tlines))

    if testdata_paths:
        grouped: OrderedDict[str, list[str]] = OrderedDict()
        for p in testdata_paths:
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


def _extract_project_path(args: list[str]) -> Path:
    for i, a in enumerate(args):
        if a == "--project-path" and i + 1 < len(args):
            return Path(args[i + 1]).resolve()
        elif a.startswith("--project-path="):
            return Path(a.split("=", 1)[1]).resolve()
    return Path.cwd().resolve()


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
    project_root = _extract_project_path(search_args)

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
        formatted = format_no_bodies(
            ev.get("results") or [],
            project_root=project_root,
            top_k=top_k,
        )
        if not formatted.strip():
            print("No relevant results found. Try rephrasing your query.")
        else:
            print(formatted)
    else:
        sections: list[str] = []
        for ev in parsed_events:
            formatted = format_no_bodies(
                ev.get("results") or [],
                project_root=project_root,
                top_k=top_k,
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
