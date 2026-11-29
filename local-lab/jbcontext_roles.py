#!/usr/bin/env python3
"""Role-descriptor (body-less) jbcontext search formatter for local-lab experiments.

Builds on Phase 1 Cuts (per-file deduplication, test eviction to Related tests, testData collapse,
15-file primary cap, UpdateChecker stderr suppression) and body-less entity spans, adding compact,
deterministic role descriptors so the agent can test every returned file against its hypothesis
and batch-read the exact right targets without dumping full code bodies:
  - File role badge: [main], [data], [ci], [build], [config], [schema], [docs], [test]
  - Intra-bundle structural links across returned files:
      * refs: #2, #3        (symbols from other returned files referenced here)
      * used by: #1         (other returned files that reference this file's declarations)
      * peers: #2, #3       (parallel sibling copies sharing a domain suffix or base type)
  - Total file lines (NL), exact full entity spans Lstart-end, enclosing type > signature,
    fixed package/import fallback labels, and up to 3 member signatures under whole-type spans
  - Compact 1-line behavioral role digest (`does:` / collapsed short expression / collection item
    count / YAML or config key-value preview) — strictly single-line, zero multi-line body dumps.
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
        for ver in ("0.9.21.1593", "0.9.22.1774", "0.9.23.1860"):
            cand = home / ".jbcontext" / "versions" / ver / "jbcontext_binary"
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
MAX_TYPE_MEMBER_SIGS = 3
MAX_LINKS_PER_KIND = 4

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

# Generic filename suffixes that should NOT by themselves create a `peers:` link across unrelated dirs
GENERIC_PEER_SUFFIXES = frozenset(
    {
        "impl",
        "util",
        "utils",
        "helper",
        "helpers",
        "base",
        "common",
        "core",
        "main",
        "index",
        "types",
        "type",
        "model",
        "models",
        "dto",
        "dtos",
        "api",
        "ext",
        "extensions",
        "module",
        "service",
        "client",
        "test",
        "tests",
        "context",
        "state",
        "result",
        "error",
        "exception",
        "config",
        "settings",
        "options",
        "factory",
        "builder",
        "manager",
        "handler",
    }
)

# Noisy/boilerplate calls omitted from `does:` digests so signal ops stand out
NOISE_CALLS = frozenset(
    {
        "if",
        "for",
        "while",
        "when",
        "switch",
        "catch",
        "return",
        "throw",
        "val",
        "var",
        "fun",
        "def",
        "class",
        "object",
        "super",
        "this",
        "typeof",
        "sizeof",
        "println",
        "print",
        "debug",
        "info",
        "warn",
        "error",
        "trace",
        "log",
        "logger",
        "toString",
        "hashCode",
        "equals",
        "let",
        "apply",
        "also",
        "run",
        "with",
        "use",
        "takeIf",
        "takeUnless",
        "listOf",
        "emptyList",
        "mutableListOf",
        "arrayListOf",
        "mutableSetOf",
        "emptySet",
        "mutableMapOf",
        "emptyMap",
        "hashMapOf",
        "mapOf",
        "setOf",
        "pair",
        "to",
        "isEmpty",
        "isNotEmpty",
        "isNullOrEmpty",
        "isBlank",
        "isNotBlank",
        "any",
        "size",
        "length",
        "count",
        "get",
        "set",
        "add",
        "addAll",
        "put",
        "remove",
        "contains",
        "joinToString",
        "toList",
        "asSequence",
        "format",
        "append",
        "StringBuilder",
        "require",
        "check",
        "assert",
        "error",
        "Pair",
        "Triple",
        "Unit",
        "Boolean",
        "String",
        "Int",
        "Long",
        "Double",
        "Float",
        "List",
        "Set",
        "Map",
        "Sequence",
        "Collection",
        "Array",
        "Throwable",
        "Exception",
        "IllegalArgumentException",
        "IllegalStateException",
        "UnsupportedOperationException",
        "Regex",
    }
)

# Collection/pipeline ops that ARE high-signal behavioral indicators (always keep in `does:`)
SIGNAL_OPS = frozenset(
    {
        "distinct",
        "distinctBy",
        "toSet",
        "sorted",
        "sortedBy",
        "sortedWith",
        "groupBy",
        "associateBy",
        "associateWith",
        "flatMap",
        "mapNotNull",
        "filter",
        "filterNot",
        "filterIsInstance",
        "partition",
        "fold",
        "reduce",
        "chunked",
        "windowed",
        "zip",
        "merge",
        "deduplicate",
        "normalize",
        "sanitize",
        "validate",
        "resolve",
        "parse",
        "serialize",
        "deserialize",
        "encode",
        "decode",
        "split",
        "replace",
        "match",
        "findAll",
        "uppercase",
        "lowercase",
        "trim",
        "startsWith",
        "endsWith",
        "firstOrNull",
        "singleOrNull",
        "lastOrNull",
        "getOrPut",
        "getOrDefault",
        "computeIfAbsent",
    }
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


def _file_role_badge(rel_path: str, file_lines: list[str] | None, is_test: bool = False) -> str:
    if is_test:
        return "[test]"
    p = rel_path.replace("\\", "/").lower()
    padded = "/" + p
    fname = p.rsplit("/", 1)[-1]
    ext = Path(fname).suffix

    if (
        "/.github/workflows/" in padded
        or "/.teamcity/" in padded
        or "/.gitlab-ci" in padded
        or fname in ("jenkinsfile", ".travis.yml", "azure-pipelines.yml")
    ):
        return "[ci]"
    if (
        p.endswith(".gradle.kts")
        or ext == ".gradle"
        or fname
        in (
            "pom.xml",
            "cargo.toml",
            "pyproject.toml",
            "package.json",
            "makefile",
            "dockerfile",
            "libs.versions.toml",
            "build.sbt",
        )
        or fname.startswith("dockerfile.")
    ):
        return "[build]"
    if (
        ext in (".proto", ".graphql", ".gql", ".avsc", ".sql", ".api", ".xsd", ".wsdl")
        or ("openapi" in fname and ext in (".yml", ".yaml", ".json"))
    ):
        return "[schema]"
    if ext in (".md", ".rst", ".adoc", ".txt") or "/docs/" in padded:
        return "[docs]"
    if ext in (".yml", ".yaml", ".properties", ".toml", ".conf", ".ini", ".cfg", ".json", ".xml", ".env"):
        return "[config]"

    # Detect predominantly static data/allowlist/enum code files
    if file_lines:
        non_empty = [ln.strip() for ln in file_lines if ln.strip() and not ln.strip().startswith(("//", "/*", "*", "package ", "import "))]
        if non_empty:
            text = "\n".join(non_empty)
            has_collection_literal = bool(
                re.search(r"\b(?:listOf|setOf|mapOf|mutableSetOf|arrayOf|HashSet|Set\.of|List\.of|Map\.of)\s*\(", text)
                or re.search(r"\benum\s+class\b", text)
            )
            func_count = sum(1 for ln in non_empty if _is_callable_decl(ln))
            # Mostly string/enum/qualified-constant entries with very few functions -> [data]
            item_lines = sum(
                1
                for ln in non_empty
                if re.match(r'^["\'][A-Za-z0-9_.\-/]+["\']\s*,?$', ln)
                or re.match(r"^(?:[A-Za-z_]\w*\.)?[A-Z][A-Z0-9_]+(?:\([^)]*\))?\s*,?$", ln)
            )
            if has_collection_literal and func_count <= 2 and (item_lines >= 6 or item_lines >= len(non_empty) * 0.45):
                return "[data]"
    return "[main]"


def _is_package_or_import_chunk(content: str | None) -> bool:
    if not content or not content.strip():
        return True
    non_blank = [ln.strip() for ln in content.splitlines() if ln.strip()]
    return all(ln.startswith(("package ", "import ", "//", "/*", "*")) for ln in non_blank)


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _strip_code_lines(lines: list[str], strip_annotations: bool = False, is_python: bool = False) -> list[str]:
    """Strip string literals (including multiline triple-quoted), comments, and optionally `@Annotation(...)`."""
    out_lines: list[str] = []
    in_triple: str | None = None
    in_block_comment = False
    annot_paren_depth = 0

    for line in lines:
        out: list[str] = []
        i = 0
        n = len(line)
        in_quote: str | None = None

        while i < n:
            if in_triple is not None:
                if line.startswith(in_triple, i):
                    qch = in_triple[0]
                    while i + 3 < n and line[i + 3] == qch:
                        i += 1
                    i += 3
                    in_triple = None
                else:
                    i += 1
                continue

            if in_block_comment:
                if line.startswith("*/", i):
                    i += 2
                    in_block_comment = False
                else:
                    i += 1
                continue

            if in_quote is not None:
                ch = line[i]
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == in_quote:
                    in_quote = None
                i += 1
                continue

            if line.startswith("//", i):
                break
            if is_python and line[i] == "#":
                break
            if not is_python and line.startswith("/*", i):
                in_block_comment = True
                i += 2
                continue
            if line.startswith('"""', i):
                in_triple = '"""'
                i += 3
                continue
            if line.startswith("'''", i):
                in_triple = "'''"
                i += 3
                continue

            ch = line[i]
            if ch in ('"', "'", "`"):
                in_quote = ch
                i += 1
                continue

            if strip_annotations:
                if annot_paren_depth > 0:
                    if ch == "(":
                        annot_paren_depth += 1
                    elif ch == ")":
                        annot_paren_depth -= 1
                        if annot_paren_depth == 0:
                            out.append(" ")
                    i += 1
                    continue

                if ch == "@":
                    prev_is_ident = i > 0 and (line[i - 1].isalnum() or line[i - 1] == "_")
                    if not prev_is_ident and i + 1 < n and (line[i + 1].isalpha() or line[i + 1] == "_"):
                        j = i + 1
                        while j < n and (line[j].isalnum() or line[j] in ("_", ".", ":")):
                            j += 1
                        if j < n and line[j] == "<":
                            ang = 1
                            j += 1
                            while j < n and ang > 0:
                                if line[j] == "<":
                                    ang += 1
                                elif line[j] == ">":
                                    ang -= 1
                                j += 1
                        k = j
                        while k < n and line[k] in (" ", "\t"):
                            k += 1
                        if k < n and line[k] == "(":
                            annot_paren_depth = 1
                            i = k + 1
                        else:
                            out.append(" ")
                            i = j
                        continue

            out.append(ch)
            i += 1

        out_lines.append("".join(out))
    return out_lines


def _strip_strings_and_line_comment(line: str) -> str:
    return _strip_code_lines([line])[0]


def _is_callable_decl(stripped: str) -> bool:
    if not stripped or stripped.startswith(
        (
            "//",
            "/*",
            "*",
            "@",
            "return ",
            "if ",
            "if(",
            "for ",
            "for(",
            "while ",
            "while(",
            "when ",
            "when(",
            "switch ",
            "try ",
            "catch ",
            "else",
        )
    ):
        return False
    return bool(CALLABLE_DECL_RE.match(stripped) or JAVA_METHOD_RE.match(stripped))


def _is_decl_line(stripped: str) -> bool:
    if not stripped or stripped.startswith(
        (
            "//",
            "/*",
            "*",
            "@",
            "return ",
            "if ",
            "if(",
            "for ",
            "for(",
            "while ",
            "while(",
            "when ",
            "when(",
            "switch ",
            "try ",
            "catch ",
            "else",
        )
    ):
        return False
    return bool(TYPE_DECL_RE.match(stripped) or _is_callable_decl(stripped) or PROP_DECL_RE.match(stripped))


def _extract_type_name(stripped: str) -> str:
    m = re.search(
        r"\b(?:companion\s+object|(?:enum\s+)?class|interface|object|record|struct|trait)\s+([A-Za-z_]\w*)?",
        stripped,
    )
    if not m:
        return stripped[:60]
    if stripped.startswith("companion object") or "companion object" in m.group(0):
        return f"companion object {m.group(1)}".strip() if m.group(1) else "companion object"
    return m.group(1) or m.group(0)


def _collapse_signature(lines: list[str], decl_idx: int, max_len: int = 105) -> str:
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
    n = len(lines)
    end_limit = min(n, decl_idx + 400)
    cleaned = _strip_code_lines(lines[decl_idx:end_limit], strip_annotations=True)
    brace_depth = 0
    seen_brace = False
    header_paren_depth = 0
    paren_depth = 0
    seen_paren_after_eq = False
    decl_indent = _indent_of(lines[decl_idx])
    seen_eq = False

    def last_non_blank_before(idx: int) -> int:
        k = idx - 1
        while k > decl_idx and not lines[k].strip():
            k -= 1
        return max(decl_idx, k)

    for offset, clean in enumerate(cleaned):
        j = decl_idx + offset
        for ch in clean:
            if ch == "{":
                brace_depth += 1
                seen_brace = True
            elif ch == "}":
                brace_depth -= 1
                if seen_brace and brace_depth <= 0:
                    if seen_eq and j + 1 < n and lines[j + 1].lstrip().startswith("."):
                        seen_brace = False
                        continue
                    return j
            elif not seen_brace and not seen_eq:
                if ch == "(":
                    header_paren_depth += 1
                elif ch == ")":
                    header_paren_depth = max(0, header_paren_depth - 1)
                elif ch == "=" and header_paren_depth == 0:
                    seen_eq = True
            elif seen_eq and not seen_brace:
                if ch == "(":
                    paren_depth += 1
                    seen_paren_after_eq = True
                elif ch == ")":
                    paren_depth -= 1
        if not seen_brace and not seen_paren_after_eq and header_paren_depth <= 0 and j > decl_idx:
            if seen_eq and lines[j].lstrip().startswith("."):
                continue
            prev_clean = cleaned[offset - 1].strip()
            if prev_clean.endswith(";"):
                return last_non_blank_before(j)
            cur_s = lines[j].strip()
            cur_clean = clean.strip()
            if cur_s and _indent_of(lines[j]) <= decl_indent and (
                (cur_clean and _is_decl_line(cur_clean)) or cur_s.startswith("@")
            ):
                return last_non_blank_before(j)
        if seen_eq and not seen_brace and seen_paren_after_eq and paren_depth <= 0:
            if j + 1 < n and lines[j + 1].lstrip().startswith("."):
                continue
            return j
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


def _extract_file_symbols_and_bases(rel_path: str, file_lines: list[str] | None) -> tuple[set[str], set[str]]:
    """Extract top-level declared symbols and non-trivial base types/interfaces from a file."""
    symbols: set[str] = set()
    bases: set[str] = set()
    stem = Path(rel_path).stem
    if len(stem) >= 4 and stem[0].isupper():
        symbols.add(stem)
    if not file_lines:
        return symbols, bases

    ext = Path(rel_path).suffix.lower()
    if ext not in BRACE_EXTS and ext != ".py":
        return symbols, bases

    for idx, raw in enumerate(file_lines):
        st = raw.strip()
        if not st or st.startswith(("//", "/*", "*", "package ", "import ", "@")):
            continue
        ind = _indent_of(raw)
        if ind > 4:
            continue
        if TYPE_DECL_RE.match(st):
            m = re.search(r"\b(?:(?:enum\s+)?class|interface|object|record|struct|trait)\s+([A-Za-z_]\w*)", st)
            if m and len(m.group(1)) >= 4:
                symbols.add(m.group(1))
            # Extract supertype/interface names from collapsed header
            hdr = _collapse_signature(file_lines, idx, max_len=240)
            for bm in re.finditer(r"(?::|\bextends\b|\bimplements\b)\s*([^{=]+)", hdr):
                rhs = bm.group(1)
                for cand in re.findall(r"\b([A-Z][A-Za-z0-9_]{3,})\b", rhs):
                    if cand not in symbols and cand not in (
                        "Any",
                        "Object",
                        "Serializable",
                        "Comparable",
                        "Cloneable",
                        "AutoCloseable",
                        "Closeable",
                        "KoinComponent",
                        "Throwable",
                        "Exception",
                        "RuntimeException",
                        "Error",
                        "String",
                        "List",
                        "Map",
                        "Set",
                    ):
                        bases.add(cand)
        elif ind == 0 and CALLABLE_DECL_RE.match(st):
            # Top-level function
            m = re.search(r"\b(?:fun|def|function|fn|func)\s+(?:<[^>]+>\s+)?(?:[A-Za-z_]\w*\.)?([A-Za-z_]\w*)", st)
            if m and len(m.group(1)) >= 5:
                symbols.add(m.group(1))
    return symbols, bases


def _split_camel_tokens(name: str) -> list[str]:
    return [t for t in re.findall(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+", name) if t]


def _compute_intra_bundle_links(
    shown_primary: list[tuple[str, list[dict[str, Any]]]],
    get_file_lines: Any,
) -> dict[int, dict[str, list[int]]]:
    """Compute `refs`, `used_by`, and `peers` among the <=15 shown primary files (1-based indices)."""
    n = len(shown_primary)
    links: dict[int, dict[str, list[int]]] = {i: {"refs": [], "used_by": [], "peers": []} for i in range(1, n + 1)}
    if n <= 1:
        return links

    file_syms: dict[int, set[str]] = {}
    file_bases: dict[int, set[str]] = {}
    file_body_text: dict[int, str] = {}
    file_stems: dict[int, tuple[str, str, list[str]]] = {}  # (parent_dir, stem, camel_tokens)

    for idx, (rel_path, _) in enumerate(shown_primary, 1):
        flines = get_file_lines(rel_path)
        syms, bases = _extract_file_symbols_and_bases(rel_path, flines)
        file_syms[idx] = syms
        file_bases[idx] = bases
        parent = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
        stem = Path(rel_path).stem
        file_stems[idx] = (parent, stem, _split_camel_tokens(stem))
        if flines:
            # Strip package/import lines so mere unused imports don't fake references,
            # though real references appear in body lines.
            code_lines = [
                ln for ln in flines if not ln.lstrip().startswith(("package ", "import ", "//"))
            ]
            file_body_text[idx] = "\n".join(code_lines)
        else:
            file_body_text[idx] = ""

    # Pre-compile regexes for declared symbols of each file
    sym_patterns: dict[int, re.Pattern[str] | None] = {}
    for j in range(1, n + 1):
        usable = sorted((s for s in file_syms[j] if len(s) >= 4), key=len, reverse=True)
        if usable:
            sym_patterns[j] = re.compile(r"\b(?:" + "|".join(re.escape(s) for s in usable) + r")\b")
        else:
            sym_patterns[j] = None

    # 1. Cross-file refs / used_by
    for i in range(1, n + 1):
        body_i = file_body_text[i]
        if not body_i:
            continue
        for j in range(1, n + 1):
            if i == j:
                continue
            pat = sym_patterns[j]
            if pat is not None and pat.search(body_i):
                links[i]["refs"].append(j)
                links[j]["used_by"].append(i)

    # 2. Parallel peers detection (shared base type OR shared domain filename suffix)
    for i in range(1, n + 1):
        par_i, stem_i, toks_i = file_stems[i]
        bases_i = file_bases[i]
        for j in range(i + 1, n + 1):
            par_j, stem_j, toks_j = file_stems[j]
            bases_j = file_bases[j]
            is_peer = False

            # Shared non-trivial base class / interface
            if bases_i and bases_j and (bases_i & bases_j):
                is_peer = True
            # Shared multi-token or specific domain suffix (e.g. *Countries, *CodegenConfig, *IssuesParser)
            elif len(toks_i) >= 2 and len(toks_j) >= 2 and stem_i != stem_j:
                # Count common trailing camel-case tokens
                common_suf: list[str] = []
                for a, b in zip(reversed(toks_i), reversed(toks_j)):
                    if a.lower() == b.lower():
                        common_suf.append(a)
                    else:
                        break
                if common_suf:
                    suf_str = "".join(reversed(common_suf)).lower()
                    if len(common_suf) >= 2 and len(suf_str) >= 7:
                        is_peer = True
                    elif len(common_suf) == 1 and len(suf_str) >= 6 and suf_str not in GENERIC_PEER_SUFFIXES:
                        is_peer = True
                    elif par_i == par_j and len(suf_str) >= 5 and suf_str not in ("impl", "util", "utils", "test", "tests"):
                        is_peer = True

            if is_peer:
                links[i]["peers"].append(j)
                links[j]["peers"].append(i)

    return links


def _summarize_collection_span(span_lines: list[str], decl_label: str = "") -> str | None:
    """If span is primarily a constant collection or enum (not a regular function), summarize item count + sample."""
    cleaned_ann = _strip_code_lines(span_lines, strip_annotations=True)
    first_non_empty = next((ln.strip() for ln in cleaned_ann if ln.strip()), "")
    if _is_callable_decl(first_non_empty) or (decl_label and _is_callable_decl(decl_label.split(">")[-1].strip())):
        return None
    clean_text = "\n".join(cleaned_ann)
    if not (
        re.search(r"\b(?:listOf|setOf|mapOf|mutableSetOf|arrayOf|Set\.of|List\.of|Map\.of)\s*\(", clean_text)
        or re.search(r"\benum\s+class\b", clean_text)
    ):
        return None
    non_empty = [ln.strip() for ln in span_lines if ln.strip() and not ln.strip().startswith(("//", "/*", "*"))]
    if not non_empty:
        return None
    str_items = [m.group(1) for ln in non_empty for m in [re.match(r'^"([^"\n]{1,40})"\s*,?$', ln)] if m]
    qual_items = [
        m.group(1)
        for ln in non_empty
        for m in [re.match(r"^([A-Za-z_]\w*\.[A-Z][A-Z0-9_]{1,35})\s*,?$", ln)]
        if m
    ]
    enum_non_empty = [ln.strip() for ln in cleaned_ann if ln.strip()]
    enum_items = [
        m.group(1)
        for ln in enum_non_empty
        for m in [re.match(r"^([A-Z][A-Z0-9_]{1,30})(?:\s*\(|\s*,|\s*$)", ln)]
        if m
    ]
    if len(str_items) >= 5 and len(str_items) >= len(non_empty) * 0.35:
        sample = ", ".join(f'"{x}"' for x in str_items[:4])
        return f"list/set ({len(str_items)} entries): {sample}, ..."
    if len(qual_items) >= 5 and len(qual_items) >= len(non_empty) * 0.35:
        sample = ", ".join(qual_items[:4])
        return f"list/set ({len(qual_items)} entries): {sample}, ..."
    if len(enum_items) >= 5 and enum_non_empty and len(enum_items) >= len(enum_non_empty) * 0.35:
        sample = ", ".join(enum_items[:4])
        return f"enum ({len(enum_items)} entries): {sample}, ..."
    return None


def _summarize_yaml_or_config_span(span_lines: list[str], start_1b: int, max_len: int = 105) -> str | None:
    """Extract 1-2 compact key: value preview pairs from a YAML/properties/gradle span."""
    previews: list[str] = []
    for offset, raw in enumerate(span_lines):
        st = raw.strip()
        if not st or st.startswith(("#", "//", "/*", "*")):
            continue
        # Skip the first line if it's purely the parent key with empty value
        if offset == 0 and st.endswith(":"):
            continue
        if ":" in st or "=" in st:
            if len(st) > 65:
                st = st[:62].rstrip() + "..."
            previews.append(f"L{start_1b + offset}: {st}")
            if len(previews) >= 2:
                break
    if not previews:
        return None
    joined = " | ".join(previews)
    return joined[: max_len - 3].rstrip() + "..." if len(joined) > max_len else joined


def _extract_short_body_part(joined: str) -> str:
    """Find top-level `=` or `{` outside parens, strings, and annotations in a collapsed short declaration."""
    i = 0
    n = len(joined)
    paren_depth = 0
    annot_paren_depth = 0
    in_triple: str | None = None
    in_quote: str | None = None
    while i < n:
        if in_triple is not None:
            if joined.startswith(in_triple, i):
                qch = in_triple[0]
                while i + 3 < n and joined[i + 3] == qch:
                    i += 1
                i += 3
                in_triple = None
            else:
                i += 1
            continue
        if in_quote is not None:
            ch = joined[i]
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if joined.startswith('"""', i):
            in_triple = '"""'
            i += 3
            continue
        if joined.startswith("'''", i):
            in_triple = "'''"
            i += 3
            continue
        ch = joined[i]
        if ch in ('"', "'", "`"):
            in_quote = ch
            i += 1
            continue
        if annot_paren_depth > 0:
            if ch == "(":
                annot_paren_depth += 1
            elif ch == ")":
                annot_paren_depth -= 1
            i += 1
            continue
        if ch == "@":
            prev_is_ident = i > 0 and (joined[i - 1].isalnum() or joined[i - 1] == "_")
            if not prev_is_ident and i + 1 < n and (joined[i + 1].isalpha() or joined[i + 1] == "_"):
                j = i + 1
                while j < n and (joined[j].isalnum() or joined[j] in ("_", ".", ":")):
                    j += 1
                k = j
                while k < n and joined[k] in (" ", "\t"):
                    k += 1
                if k < n and joined[k] == "(":
                    annot_paren_depth = 1
                    i = k + 1
                else:
                    i = j
                continue
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
        elif paren_depth == 0:
            if ch == "=":
                return joined[i + 1 :].strip()
            if ch == "{":
                return joined[i + 1 :].rstrip("}").strip()
        i += 1
    return ""


def _slice_body_after_header(cleaned_span: list[str], is_python: bool = False) -> list[str] | None:
    """For a declaration span, return cleaned body lines strictly after top-level `{`, `=`, or Python `:`.
    Returns None if the declaration has no body (e.g., an interface/abstract method)."""
    first_idx = next((idx for idx, ln in enumerate(cleaned_span) if ln.strip()), None)
    if first_idx is None:
        return None
    first_clean = cleaned_span[first_idx].strip()
    is_callable = _is_callable_decl(first_clean)
    is_type = bool(TYPE_DECL_RE.match(first_clean))
    is_prop = bool(PROP_DECL_RE.match(first_clean))
    if not (is_callable or is_type or is_prop):
        return cleaned_span

    paren_depth = 0
    seen_open_paren = False
    is_py_def = is_python or first_clean.startswith(("def ", "async def "))
    for k in range(first_idx, len(cleaned_span)):
        ln = cleaned_span[k]
        for pos, ch in enumerate(ln):
            if ch == "(":
                paren_depth += 1
                seen_open_paren = True
            elif ch == ")":
                paren_depth = max(0, paren_depth - 1)
            elif paren_depth == 0:
                if is_callable and is_py_def:
                    if ch == ":" and seen_open_paren:
                        return [ln[pos + 1 :]] + cleaned_span[k + 1 :]
                elif is_type:
                    if ch == "{":
                        return [ln[pos + 1 :]] + cleaned_span[k + 1 :]
                else:
                    if ch in ("{", "="):
                        return [ln[pos + 1 :]] + cleaned_span[k + 1 :]
    return None


def _summarize_code_behavior(
    file_lines: list[str],
    start_1b: int,
    end_1b: int,
    decl_label: str = "",
    max_len: int = 110,
    is_python: bool = False,
) -> str | None:
    """Produce a single-line behavioral `does:` digest of a code entity (no multi-line body)."""
    n = len(file_lines)
    s_idx = max(0, min(start_1b - 1, n - 1))
    e_idx = max(s_idx, min(end_1b - 1, n - 1))
    span_lines = file_lines[s_idx : e_idx + 1]
    if not span_lines:
        return None

    cleaned_all = _strip_code_lines(file_lines[: e_idx + 1], strip_annotations=True, is_python=is_python)
    cleaned_span = cleaned_all[s_idx : e_idx + 1]

    # 1. Collection / enum summary
    col_sum = _summarize_collection_span(span_lines, decl_label=decl_label)
    if col_sum:
        return col_sum

    # 2. Short expression-body or tiny function (<= 5 non-empty lines): collapse the expression/body inline!
    non_empty = [
        ln.strip()
        for ln, cln in zip(span_lines, cleaned_span)
        if ln.strip() and cln.strip() and not ln.strip().startswith(("//", "/*", "*"))
    ]
    if 1 < len(non_empty) <= 5 and not TYPE_DECL_RE.match(non_empty[0]):
        joined = re.sub(r"\s+", " ", " ".join(non_empty))
        body_part = _extract_short_body_part(joined)
        if body_part and len(body_part) <= max_len:
            return body_part

    # 3. Extract ordered distinct signal operations & control constructs from body lines
    body_cleaned = _slice_body_after_header(cleaned_span, is_python=is_python)
    if body_cleaned is None:
        return None

    # Extract own declared function name so we don't list the function's own header as a call
    own_name = ""
    m_own = re.search(r"\b(?:fun|def|function|fn|func)\s+(?:<[^>]+>\s+)?(?:[A-Za-z_]\w*\.)?([A-Za-z_]\w*)", decl_label)
    if m_own:
        own_name = m_own.group(1)

    steps: list[str] = []
    seen: set[str] = set()

    def push(tok: str) -> None:
        key = tok.lower()
        if key in seen or len(steps) >= 8:
            return
        seen.add(key)
        steps.append(tok)

    for raw_clean in body_cleaned:
        clean = raw_clean.strip()
        if not clean or clean.startswith(("@", "//", "/*", "*")):
            continue
        # Control constructs
        m_when = re.search(r"\b(?:when|switch)\s*\(([^)]{1,35})\)", clean)
        if m_when:
            expr = re.sub(r"\s+", " ", m_when.group(1)).strip()
            push(f"when({expr})")
        elif re.match(r"^(?:for|while)\s*\(", clean):
            m_for = re.match(r"^for\s*\(\s*(\w+)\s+in\s+([A-Za-z_][\w.]{0,25})", clean)
            if m_for:
                push(f"loop({m_for.group(2)})")
            else:
                push("loop")
        elif re.match(r"^catch\s*\(", clean):
            push("catch")

        # Chained/qualified calls & notable calls: `obj.method(` or `method(` or `.op {`
        for cm in re.finditer(r"(?:([A-Za-z_]\w*)\.)?([A-Za-z_]\w*)\s*(?:\(|\{)", clean):
            recv, name = cm.group(1), cm.group(2)
            if name == own_name and not recv:
                continue
            if recv and recv.lower() in ("logger", "log", "console", "system", "math"):
                continue
            if name in NOISE_CALLS and name not in SIGNAL_OPS:
                continue
            if len(name) <= 2 and name not in ("in", "to"):
                continue
            # Preserve informative receiver if it's a service/parser/client/object (capitalized or service-like)
            if recv and (recv[0].isupper() or recv.endswith(("Service", "Client", "Parser", "Provider", "Repository", "Config"))):
                push(f"{recv}.{name}")
            else:
                push(name)

    if not steps:
        return None
    digest = " -> ".join(steps)
    return digest[: max_len - 3].rstrip() + "..." if len(digest) > max_len else digest


def _extract_member_signatures(
    rel_path: str,
    file_lines: list[str] | None,
    start_1b: int,
    end_1b: int,
    max_members: int = MAX_TYPE_MEMBER_SIGS,
) -> list[tuple[int, int, str, str | None]]:
    """For a whole-type span, list up to `max_members` member signatures + optional 1-line digest."""
    if not file_lines or max_members <= 0:
        return []
    ext = Path(rel_path).suffix.lower()
    is_brace = ext in BRACE_EXTS
    is_py = ext == ".py"
    if not (is_brace or is_py):
        return []

    n = len(file_lines)
    s_idx = max(0, min(start_1b - 1, n - 1))
    e_idx = max(s_idx, min(end_1b - 1, n - 1))
    type_indent = _indent_of(file_lines[s_idx])

    def block_end_for(idx: int) -> int:
        return (
            _find_brace_block_end(file_lines, idx, e_idx)
            if is_brace
            else _find_python_block_end(file_lines, idx, e_idx)
        )

    callables: list[tuple[bool, int, int, str, str | None]] = []
    props: list[tuple[bool, int, int, str, str | None]] = []
    member_indent: int | None = None

    cleaned_lines = _strip_code_lines(file_lines[: e_idx + 1], strip_annotations=True, is_python=is_py)

    # For brace languages, skip past the type's primary constructor / header until opening `{`
    j = s_idx + 1
    if is_brace:
        found_open_brace = "{" in cleaned_lines[s_idx]
        while not found_open_brace and j <= e_idx:
            if "{" in cleaned_lines[j]:
                found_open_brace = True
                j += 1
                break
            j += 1
        if not found_open_brace:
            return []
    while j <= e_idx:
        st = cleaned_lines[j].strip()
        if not st or st.startswith(("//", "/*", "*", "@", "}", "{")):
            j += 1
            continue
        ind = _indent_of(file_lines[j])
        if ind <= type_indent:
            j += 1
            continue
        if member_indent is None:
            if _is_decl_line(st):
                member_indent = ind
            else:
                j += 1
                continue
        if ind == member_indent and _is_decl_line(st):
            m_end = min(block_end_for(j), e_idx)
            sig = _collapse_signature(file_lines, j, max_len=90)
            is_private = st.startswith("private ")
            digest = _summarize_code_behavior(file_lines, j + 1, m_end + 1, decl_label=sig, max_len=95, is_python=is_py)
            if _is_callable_decl(st):
                callables.append((is_private, j + 1, m_end + 1, sig, digest))
            elif PROP_DECL_RE.match(st) and not st.startswith("private const "):
                props.append((is_private, j + 1, m_end + 1, sig, digest))
            j = max(j + 1, m_end + 1)
            continue
        j += 1

    ordered = (
        [x for x in callables if not x[0]]
        + [x for x in callables if x[0]]
        + [x for x in props if not x[0]]
    )
    return [(ms, me, sig, dig) for _, ms, me, sig, dig in ordered[:max_members]]


def _resolve_entity_span(
    rel_path: str,
    file_lines: list[str] | None,
    chunk_start: int,
    chunk_end: int,
    chunk_content: str | None,
) -> tuple[int, int, str]:
    ext = Path(rel_path).suffix.lower()
    if not file_lines:
        first = next((ln.strip() for ln in (chunk_content or "").splitlines() if ln.strip()), "")
        return chunk_start, chunk_end, first[:100]

    n = len(file_lines)
    s_idx = max(0, min(chunk_start - 1, n - 1))
    e_idx = max(s_idx, min(chunk_end - 1, n - 1))

    # YAML / workflow files
    if ext in (".yml", ".yaml"):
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

    is_brace = ext in BRACE_EXTS
    is_py = ext == ".py"

    def block_end_for(idx: int) -> int:
        return (
            _find_brace_block_end(file_lines, idx, e_idx)
            if is_brace
            else _find_python_block_end(file_lines, idx, e_idx)
        )

    if is_brace or is_py:
        scan_limit = min(n, max(e_idx + 2, s_idx + 40))
        cleaned_lines = _strip_code_lines(file_lines[:scan_limit], strip_annotations=True, is_python=is_py)

        def find_enclosing_callable(from_idx: int, max_ind: int) -> int | None:
            for j in range(from_idx - 1, max(-1, from_idx - 160), -1):
                st = cleaned_lines[j].strip()
                if not st or st.startswith(("//", "/*", "*", "@")):
                    continue
                ind = _indent_of(file_lines[j])
                if ind < max_ind and _is_callable_decl(st):
                    if block_end_for(j) >= from_idx:
                        return j
                if ind < max_ind and TYPE_DECL_RE.match(st) and block_end_for(j) >= from_idx:
                    return None
            return None

        decl_idx: int | None = None
        for j in range(s_idx, scan_limit):
            st = cleaned_lines[j].strip()
            if not st or st.startswith(("@", "//", "*", "package ", "import ")):
                continue
            if TYPE_DECL_RE.match(st) or _is_callable_decl(st):
                decl_idx = j
            elif PROP_DECL_RE.match(st):
                enc = find_enclosing_callable(j, _indent_of(file_lines[j]))
                decl_idx = enc if enc is not None else j
            break

        if decl_idx is None:
            chunk_ind = 999
            for j in range(s_idx, min(e_idx + 1, s_idx + 6)):
                if file_lines[j].strip():
                    chunk_ind = _indent_of(file_lines[j])
                    break
            decl_idx = find_enclosing_callable(s_idx, chunk_ind + 1)
            if decl_idx is None:
                for j in range(s_idx - 1, max(-1, s_idx - 120), -1):
                    st = cleaned_lines[j].strip()
                    if not st or st.startswith(("//", "/*", "*", "@")):
                        continue
                    if _is_decl_line(st) and _indent_of(file_lines[j]) <= chunk_ind:
                        if block_end_for(j) >= s_idx:
                            decl_idx = j
                            break

        if decl_idx is not None:
            decl_stripped = cleaned_lines[decl_idx].strip()
            is_type_decl = bool(TYPE_DECL_RE.match(decl_stripped))
            sig = _collapse_signature(file_lines, decl_idx)

            ent_end_idx = block_end_for(decl_idx)
            if is_type_decl and (e_idx - s_idx) < 80 and (ent_end_idx - decl_idx) > 120:
                ent_start = s_idx + 1
                ent_end = e_idx + 1
            else:
                ent_start = decl_idx + 1
                ent_end = max(ent_end_idx + 1, e_idx + 1)

            outer_type = ""
            if not is_type_decl:
                d_ind = _indent_of(file_lines[decl_idx])
                for j in range(decl_idx - 1, -1, -1):
                    st = cleaned_lines[j].strip()
                    if st and _indent_of(file_lines[j]) < d_ind and TYPE_DECL_RE.match(st):
                        if block_end_for(j) >= decl_idx:
                            outer_type = _extract_type_name(st)
                            break

            label = f"{outer_type} > {sig}" if outer_type else sig
            if len(label) > 115:
                label = label[:112].rstrip() + "..."
            return ent_start, ent_end, label

        first = ""
        fallback_start = chunk_start
        for j in range(s_idx, scan_limit):
            st_clean = cleaned_lines[j].strip()
            if st_clean and not st_clean.startswith(("//", "/*", "*", "{", "}", "@", "package ", "import ")):
                first = file_lines[j].strip()
                fallback_start = j + 1
                break
        if not first and s_idx < n:
            first = file_lines[s_idx].strip()
        return fallback_start, max(fallback_start, chunk_end), first[:100]

    first = ""
    fallback_start = chunk_start
    for j in range(s_idx, min(n, max(e_idx + 1, s_idx + 25))):
        st = file_lines[j].strip()
        if st and not st.startswith(("//", "/*", "*", "{", "}", "@", "package ", "import ")):
            first = st
            fallback_start = j + 1
            break
    if not first and s_idx < n:
        first = file_lines[s_idx].strip()
    return fallback_start, max(fallback_start, chunk_end), first[:100]


def _merge_file_spans(spans: list[dict[str, Any]], max_spans: int) -> tuple[list[dict[str, Any]], int]:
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

    filtered.sort(key=lambda x: (x["start"], -(x["end"] - x["start"])))
    merged: list[dict[str, Any]] = []
    for sp in filtered:
        if merged and sp["start"] <= merged[-1]["end"]:
            prev = merged[-1]
            if sp["score"] > prev["score"] or (">" in sp["label"] and ">" not in prev["label"]):
                prev["label"] = sp["label"]
            prev["end"] = max(prev["end"], sp["end"])
            prev["score"] = max(prev["score"], sp["score"])
        else:
            merged.append(dict(sp))

    top_spans = sorted(merged, key=lambda x: (-x["score"], x["start"]))[:max_spans]
    omitted = max(0, len(merged) - len(top_spans))
    top_spans.sort(key=lambda x: x["start"])
    return top_spans, omitted


def format_roles(
    results: list[dict[str, Any]],
    *,
    project_root: Path | None = None,
    top_k: int = MAX_ITEMS_DEFAULT,
    query: str | None = None,
) -> str:
    max_items = max(0, top_k)
    if max_items == 0:
        return ""

    file_cache: dict[str, list[str] | None] = {}

    def get_file_lines(rel_path: str) -> list[str] | None:
        if rel_path in file_cache:
            return file_cache[rel_path]
        if project_root is None:
            file_cache[rel_path] = None
            return None
        fp = project_root / rel_path
        if not fp.is_file():
            file_cache[rel_path] = None
            return None
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = None
        file_cache[rel_path] = lines
        return lines

    prod_files: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    test_files: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    testdata_paths: list[str] = []
    seen_td: set[str] = set()

    for r in results:
        score = float(r["score"])
        if score <= FILENAME_THRESHOLD:
            continue
        path = r["path"]
        content = r.get("content")
        start_line = int(r.get("start_line") or 1)
        n_lines = max(1, len((content or "").splitlines()))
        end_line = start_line + n_lines - 1
        role = classify_result(path, content)

        if role == "TEST_DATA":
            if path not in seen_td:
                seen_td.add(path)
                testdata_paths.append(path)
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

    # Compute intra-bundle structural links (refs, used_by, peers) across shown primary files
    bundle_links = _compute_intra_bundle_links(shown_primary, get_file_lines)
    short_names = {i: Path(rel_path).stem for i, (rel_path, _) in enumerate(shown_primary, 1)}
    parsed_query = _parse_query(query)
    file_haystacks = (
        [_build_file_haystack_lower(rel_path, get_file_lines(rel_path), chunks) for rel_path, chunks in shown_primary]
        if (parsed_query["all_terms"] or parsed_query["code_style_terms"])
        else []
    )
    bundle_zero_domain_terms = _compute_bundle_zero_domain_terms(parsed_query, file_haystacks)

    def fmt_link_list(ids: list[int], include_names: bool = False) -> str:
        shown = ids[:MAX_LINKS_PER_KIND]
        if include_names:
            items = [f"#{k}({short_names[k]})" for k in shown]
        else:
            items = [f"#{k}" for k in shown]
        if len(ids) > MAX_LINKS_PER_KIND:
            items.append(f"+{len(ids) - MAX_LINKS_PER_KIND}")
        return ", ".join(items)

    def build_spans_for_file(
        rel_path: str, chunks: list[dict[str, Any]], max_spans: int
    ) -> tuple[int | None, list[dict[str, Any]], int]:
        flines = get_file_lines(rel_path)
        total_lines = len(flines) if flines is not None else None
        real_chunks = [c for c in chunks if not c["is_pkg_import"]] or chunks
        resolved_spans: list[dict[str, Any]] = []
        for c in real_chunks:
            es, ee, lbl = _resolve_entity_span(rel_path, flines, c["start_line"], c["end_line"], c["content"])
            resolved_spans.append({"start": es, "end": ee, "label": lbl, "score": c["score"]})
        merged, omitted = _merge_file_spans(resolved_spans, max_spans)
        return total_lines, merged, omitted

    blocks: list[str] = []
    for pos, (rel_path, chunks) in enumerate(shown_primary, 1):
        flines = get_file_lines(rel_path)
        total_lines, spans, omitted_sp = build_spans_for_file(rel_path, chunks, MAX_SPANS_PER_FILE)
        badge = _file_role_badge(rel_path, flines, is_test=using_test_fallback)
        size_tag = f" ({total_lines}L)" if total_lines is not None else ""

        # Compact relationship descriptor line / header suffix
        lk = bundle_links.get(pos, {})
        rel_parts: list[str] = []
        if lk.get("used_by"):
            rel_parts.append(f"used by: {fmt_link_list(lk['used_by'])}")
        if lk.get("refs"):
            rel_parts.append(f"refs: {fmt_link_list(lk['refs'])}")
        if lk.get("peers"):
            rel_parts.append(f"peers: {fmt_link_list(lk['peers'], include_names=True)}")
        rel_suffix = f"  [{'; '.join(rel_parts)}]" if rel_parts else ""

        lines_out = [f"{pos}. {badge} File: {rel_path}{size_tag}{rel_suffix}"]

        ext = Path(rel_path).suffix.lower()
        is_code = ext in BRACE_EXTS or ext == ".py"
        is_cfg = badge in ("[ci]", "[build]", "[config]", "[schema]")
        real_chunks = [c for c in chunks if not c["is_pkg_import"]] or chunks
        best_chunk = max(real_chunks, key=lambda c: c["score"])
        primary_span = next(
            (sp for sp in spans if sp["start"] <= best_chunk["start_line"] <= sp["end"]),
            max(spans, key=lambda s: s["score"]) if spans else None,
        )
        no_literal_tag = (
            _compute_entry_no_literal_tag(parsed_query, bundle_zero_domain_terms, file_haystacks[pos - 1])
            if pos <= 3 and file_haystacks
            else ""
        )
        emitted_disambig = False

        for sp in spans:
            rng = f"L{sp['start']}-{sp['end']}" if sp["end"] > sp["start"] else f"L{sp['start']}"
            if sp["label"]:
                lines_out.append(f"   {rng}: {sp['label']}")
            else:
                lines_out.append(f"   {rng}")

            span_emitted_lines = [sp["label"]]
            has_collection_or_values = False

            if flines is not None:
                # Whole-type span -> list up to 3 member signatures + their 1-line digests
                if (
                    is_code
                    and sp["label"]
                    and ">" not in sp["label"]
                    and TYPE_DECL_RE.match(sp["label"])
                    and (sp["end"] - sp["start"]) >= 4
                ):
                    col_sum = _summarize_collection_span(flines[max(0, sp["start"] - 1) : min(len(flines), sp["end"])])
                    if col_sum:
                        lines_out.append(f"     does: {col_sum}")
                        span_emitted_lines.append(col_sum)
                        has_collection_or_values = True
                    members = _extract_member_signatures(rel_path, flines, sp["start"], sp["end"])
                    for ms, me, msig, mdig in members:
                        mrng = f"L{ms}-{me}" if me > ms else f"L{ms}"
                        if mdig and mdig not in msig:
                            lines_out.append(f"     - {mrng}: {msig}  | does: {mdig}")
                            span_emitted_lines.extend([msig, mdig])
                        else:
                            lines_out.append(f"     - {mrng}: {msig}")
                            span_emitted_lines.append(msig)
                elif is_code and (sp["end"] - sp["start"]) >= 2:
                    dig = _summarize_code_behavior(
                        flines, sp["start"], sp["end"], decl_label=sp["label"], is_python=(ext == ".py")
                    )
                    if dig and dig not in sp["label"]:
                        lines_out.append(f"     does: {dig}")
                        span_emitted_lines.append(dig)
                        if dig.startswith(("list/set (", "enum (")):
                            has_collection_or_values = True
                elif is_cfg:
                    prev = _summarize_yaml_or_config_span(
                        flines[max(0, sp["start"] - 1) : min(len(flines), sp["end"])], sp["start"]
                    )
                    if prev and prev not in sp["label"]:
                        lines_out.append(f"     values: {prev}")
                        span_emitted_lines.append(prev)
                        has_collection_or_values = True

            if pos <= 3 and not emitted_disambig and sp is primary_span:
                dline = _build_disambiguation_line(
                    flines=flines,
                    best_chunk=best_chunk,
                    span=sp,
                    is_code=is_code,
                    is_python=(ext == ".py"),
                    has_collection_or_values=has_collection_or_values,
                    already_shown_texts=span_emitted_lines,
                    parsed_query=parsed_query,
                    no_literal_tag=no_literal_tag,
                )
                if dline:
                    lines_out.append(dline)
                    emitted_disambig = True

        if pos <= 3 and not emitted_disambig and no_literal_tag:
            lines_out.append(f"     note: {no_literal_tag}")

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
                tlines.append(f"- [test] {rel_path}{size_tag} [{span_str}]")
            else:
                tlines.append(f"- [test] {rel_path}{size_tag}")
        blocks.append("\n".join(tlines))

    if testdata_paths:
        grouped: OrderedDict[str, list[str]] = OrderedDict()
        for p in testdata_paths:
            parent = p.rsplit("/", 1)[0] if "/" in p else ""
            grouped.setdefault(parent, []).append(p)
        entries: list[str] = []
        for parent, items in grouped.items():
            if len(items) >= 2 and parent:
                entries.append(f"- [fixture] {parent}/ ({len(items)} test data files)")
            else:
                entries.append(f"- [fixture] {items[0]}")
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


_QUERY_TOKEN_RE = re.compile(r"[A-Za-z0-9_./:-]+")
_QUERY_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{2,}")
_CAMEL_SUB_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+")

_QUERY_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "when", "where", "what", "which", "while",
    "into", "onto", "upon", "about", "after", "before", "between", "under", "over", "only", "also",
    "even", "still", "than", "then", "them", "they", "their", "there", "these", "those", "such",
    "some", "each", "every", "both", "either", "neither", "other", "another", "same", "more", "most",
    "less", "least", "very", "just", "should", "would", "could", "shall", "might", "must", "will",
    "does", "dont", "cant", "cannot", "aren", "isn", "wasn", "weren", "haven", "hasn", "hadn",
    "have", "has", "had", "been", "being", "were", "make", "made", "makes", "making", "used", "using",
    "uses", "work", "works", "working", "need", "needs", "needed", "like", "how", "why", "who",
    "not", "all", "any", "but", "can", "get", "gets", "got", "set", "sets", "new", "old", "one", "two",
    "out", "off", "per", "via", "its", "our", "your",
}

_COMMON_QUERY_PROSE_WORDS = {
    "code", "file", "files", "class", "classes", "method", "methods", "function", "functions",
    "interface", "interfaces", "module", "modules", "package", "packages", "type", "types",
    "value", "values", "field", "fields", "property", "properties", "parameter", "parameters",
    "implementation", "implementations", "behavior", "behaviour", "handle", "handles", "handling",
    "handled", "support", "supports", "supported", "check", "checks", "checking", "checked",
    "issue", "issues", "error", "errors", "bug", "bugs", "fix", "fixes", "fixed", "change",
    "changes", "changed", "update", "updates", "updated", "allow", "allows", "allowed",
    "affect", "affects", "affected", "expected", "observed", "instead", "without", "missing",
    "wrong", "broken", "invalid", "valid", "correct", "properly", "default", "current", "existing",
    "different", "multiple", "single", "empty", "relative", "actual", "cause", "causes", "caused",
    "return", "returns", "returned", "throw", "throws", "thrown", "call", "calls", "called",
    "pass", "passed", "passing", "fail", "fails", "failed", "failing", "test", "tests",
    "parse", "parsed", "parser", "parsers", "parsing", "format", "formatted", "formatter", "formatting",
    "resolve", "resolved", "resolver", "resolving", "resolution", "extract", "extracted", "extracting",
    "convert", "converted", "converter", "converting", "filter", "filtered", "filtering",
    "lookup", "search", "validate", "validated", "validator", "validation", "compute", "computed",
    "generate", "generated", "generator", "generating", "generation", "process", "processed", "processing",
    "execute", "executed", "executing", "execution", "create", "created", "creating", "delete", "deleted",
    "read", "reading", "write", "writing", "load", "loaded", "loading", "build", "builds", "building",
}

_GENERIC_ACRONYMS = {
    "API", "REST", "HTTP", "HTTPS", "URL", "URI", "JSON", "YAML", "YML", "XML", "SQL", "CLI",
    "JVM", "JDK", "SDK", "DTO", "DAO", "IDE", "VCS", "GIT", "SSH", "TLS", "SSL", "CSS", "HTML",
    "UTF", "UUID", "TCP", "UDP", "CPU", "RAM", "EOF",
}


def _extract_query_arg(args: list[str]) -> str | None:
    opts_with_val = {
        "--project-path", "--git-remote-url", "--index-alias", "--limit", "--revision",
        "--path-filter", "-p", "--branch", "--renderer", "--reranker", "--model", "--max-steps",
    }
    i = 0
    while i < len(args):
        a = args[i]
        if a in opts_with_val:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        return a
    return None


def _parse_query(query: str | None) -> dict[str, list[str]]:
    if not query or not query.strip():
        return {"all_terms": [], "code_style_terms": [], "domain_candidate_terms": []}
    all_terms: OrderedDict[str, None] = OrderedDict()
    code_terms: OrderedDict[str, None] = OrderedDict()
    domain_terms: OrderedDict[str, None] = OrderedDict()
    for m in _QUERY_TOKEN_RE.finditer(query):
        raw = m.group(0).strip(".,;:/").lstrip("-_")
        if len(raw) < 3 or raw.isdigit():
            continue
        has_inner_upper = any(ch.isupper() for ch in raw[1:]) and any(ch.islower() for ch in raw)
        is_all_caps = (
            len(raw) >= 4
            and any(ch.isupper() for ch in raw)
            and all(ch.isupper() or ch.isdigit() or ch == "_" for ch in raw)
            and raw not in _GENERIC_ACRONYMS
        )
        has_code_sep = len(raw) >= 4 and any(ch.isalpha() for ch in raw) and any(c in raw for c in ".-_/")
        is_code_style = has_inner_upper or is_all_caps or has_code_sep
        if is_code_style:
            code_terms[raw] = None
        lower_clean = raw.lower().strip("-._/")
        if len(lower_clean) >= 3 and any(ch.isalpha() for ch in lower_clean) and lower_clean not in _QUERY_STOPWORDS:
            all_terms[lower_clean] = None
        for wm in _QUERY_WORD_RE.finditer(raw):
            w = wm.group(0).lower()
            if len(w) >= 3 and w not in _QUERY_STOPWORDS:
                all_terms[w] = None
        if has_inner_upper:
            for cm in _CAMEL_SUB_RE.finditer(raw):
                sub = cm.group(0).lower()
                if len(sub) >= 3 and sub not in _QUERY_STOPWORDS:
                    all_terms[sub] = None
        if (
            not is_code_style
            and raw.isalpha()
            and len(lower_clean) >= 5
            and lower_clean not in _QUERY_STOPWORDS
            and lower_clean not in _COMMON_QUERY_PROSE_WORDS
        ):
            domain_terms[lower_clean] = None
    return {
        "all_terms": list(all_terms.keys()),
        "code_style_terms": list(code_terms.keys()),
        "domain_candidate_terms": list(domain_terms.keys()),
    }


def _build_file_haystack_lower(rel_path: str, flines: list[str] | None, chunks: list[dict[str, Any]]) -> str:
    if flines is not None:
        return rel_path.lower() + "\n" + "\n".join(flines).lower()
    return rel_path.lower() + "\n" + "\n".join((c.get("content") or "").lower() for c in chunks)


def _term_matches_haystack(term: str, haystack_lower: str) -> bool:
    raw_lower = term.lower()
    if raw_lower in haystack_lower:
        return True
    cleaned = raw_lower.strip("-._/")
    if not cleaned or cleaned in haystack_lower:
        return True
    if len(cleaned) >= 5 and cleaned.isalpha():
        stems: list[str] = []
        if cleaned.endswith("ing") and len(cleaned) >= 7:
            stems.extend([cleaned[:-3], cleaned[:-3] + "e"])
        if cleaned.endswith("ed") and len(cleaned) >= 6:
            stems.extend([cleaned[:-2], cleaned[:-1]])
        if cleaned.endswith("ies") and len(cleaned) >= 6:
            stems.append(cleaned[:-3] + "y")
        if cleaned.endswith("es") and len(cleaned) >= 6:
            stems.append(cleaned[:-2])
        if cleaned.endswith("s") and not cleaned.endswith("ss") and len(cleaned) >= 5:
            stems.append(cleaned[:-1])
        if any(len(s) >= 4 and s in haystack_lower for s in stems):
            return True
    return False


def _compute_bundle_zero_domain_terms(parsed_query: dict[str, list[str]], file_haystacks: list[str]) -> list[str]:
    if len(file_haystacks) < 2 or not parsed_query["domain_candidate_terms"]:
        return []
    matched_other = sum(
        1 for t in parsed_query["all_terms"] if any(_term_matches_haystack(t, h) for h in file_haystacks)
    )
    if matched_other < 3:
        return []
    missing_all = [
        t for t in parsed_query["domain_candidate_terms"] if not any(_term_matches_haystack(t, h) for h in file_haystacks)
    ]
    return missing_all if 1 <= len(missing_all) <= 2 else []


def _compute_entry_no_literal_tag(
    parsed_query: dict[str, list[str]], bundle_zero_domain_terms: list[str], haystack_lower: str
) -> str:
    if len(parsed_query["all_terms"]) >= 2 and not any(
        _term_matches_haystack(t, haystack_lower) for t in parsed_query["all_terms"]
    ):
        return "[0 literal query terms]"
    missing: OrderedDict[str, None] = OrderedDict()
    for ct in parsed_query["code_style_terms"]:
        if not _term_matches_haystack(ct, haystack_lower):
            missing[ct] = None
    for dt in bundle_zero_domain_terms:
        if not _term_matches_haystack(dt, haystack_lower):
            missing[dt] = None
    if not missing:
        return ""
    return f"[no literal: {', '.join(list(missing.keys())[:2])}]"


def _find_body_start_line_1b(
    cleaned_all: list[str], span_start_1b: int, span_end_1b: int, is_python: bool
) -> int | None:
    if not cleaned_all:
        return None
    s_idx = max(0, min(len(cleaned_all) - 1, span_start_1b - 1))
    e_idx = max(s_idx, min(len(cleaned_all) - 1, span_end_1b - 1))
    first_idx = next((k for k in range(s_idx, e_idx + 1) if cleaned_all[k].strip()), -1)
    if first_idx == -1:
        return None
    first_clean = cleaned_all[first_idx].strip()
    is_callable = _is_callable_decl(first_clean)
    is_type = bool(TYPE_DECL_RE.match(first_clean))
    is_prop = bool(PROP_DECL_RE.match(first_clean))
    if not (is_callable or is_type or is_prop):
        return span_start_1b
    paren_depth = 0
    seen_open_paren = False
    is_py_def = is_python or first_clean.startswith(("def ", "async def "))
    for k in range(first_idx, e_idx + 1):
        ln = cleaned_all[k]
        for pos, ch in enumerate(ln):
            if ch == "(":
                paren_depth += 1
                seen_open_paren = True
            elif ch == ")":
                paren_depth = max(0, paren_depth - 1)
            elif paren_depth == 0:
                if is_callable and is_py_def:
                    opener = ch == ":" and seen_open_paren
                elif is_type:
                    opener = ch == "{"
                else:
                    opener = ch in ("{", "=")
                if opener:
                    trailing = ln[pos + 1 :].strip()
                    if trailing and not all(c in "{}()[];," for c in trailing):
                        return k + 1
                    return k + 2
    return None


def _build_disambiguation_line(
    *,
    flines: list[str] | None,
    best_chunk: dict[str, Any],
    span: dict[str, Any],
    is_code: bool,
    is_python: bool,
    has_collection_or_values: bool,
    already_shown_texts: list[str],
    parsed_query: dict[str, list[str]],
    no_literal_tag: str,
) -> str | None:
    def score_line(line_1b: int, raw_line: str, clean_line: str, in_chunk: bool) -> tuple[int, int, int, str] | None:
        clean = clean_line.strip()
        if not clean or all(c in "{}()[];,:" for c in clean):
            return None
        if clean.startswith(("//", "/*", "*", "@", "package ", "import ")):
            return None
        norm_raw = re.sub(r"\s+", " ", raw_line.strip())
        if len(norm_raw) < 4:
            return None
        raw_lower = norm_raw.lower()
        q_score = sum(30 for ct in parsed_query["code_style_terms"] if _term_matches_haystack(ct, raw_lower))
        q_score += sum(12 for t in parsed_query["all_terms"] if _term_matches_haystack(t, raw_lower))
        s = q_score + (10 if in_chunk else 0)
        if '"' in norm_raw or "'" in norm_raw:
            s += 6
        if any(op in clean for op in ("return ", "throw ", "==", "!=", "<=", ">=")):
            s += 6
        if 16 <= len(norm_raw) <= 120:
            s += 3
        return (s, -line_1b, q_score, norm_raw)

    candidates: list[tuple[int, int, int, str]] = []
    if flines:
        max_line_1b = min(len(flines), max(best_chunk["end_line"], span["end"]))
        cleaned_all = _strip_code_lines(flines[:max_line_1b], strip_annotations=True, is_python=is_python)
        body_start_1b = _find_body_start_line_1b(cleaned_all, span["start"], max_line_1b, is_python) if is_code else span["start"]
        if body_start_1b is not None and body_start_1b <= max_line_1b:
            c_start = max(body_start_1b, best_chunk["start_line"])
            c_end = min(max_line_1b, best_chunk["end_line"])
            for ln_1b in range(c_start, c_end + 1):
                if ln_1b == span["start"] and span["end"] > span["start"]:
                    continue
                cand = score_line(ln_1b, flines[ln_1b - 1], cleaned_all[ln_1b - 1], True)
                if cand:
                    candidates.append(cand)
            if not candidates:
                fb_end = min(max_line_1b, min(span["end"], body_start_1b + 24))
                for ln_1b in range(body_start_1b, fb_end + 1):
                    if ln_1b == span["start"] and span["end"] > span["start"]:
                        continue
                    cand = score_line(ln_1b, flines[ln_1b - 1], cleaned_all[ln_1b - 1], False)
                    if cand:
                        candidates.append(cand)
    elif best_chunk.get("content"):
        chunk_lines = str(best_chunk["content"]).splitlines()
        cleaned_chunk = _strip_code_lines(chunk_lines, strip_annotations=True, is_python=is_python)
        for idx, raw_ln in enumerate(chunk_lines):
            ln_1b = best_chunk["start_line"] + idx
            if idx == 0 and len(chunk_lines) > 1 and _is_decl_line(cleaned_chunk[idx].strip()):
                continue
            cand = score_line(ln_1b, raw_ln, cleaned_chunk[idx], True)
            if cand:
                candidates.append(cand)

    best = max(candidates) if candidates else None
    chosen = None
    if best is not None:
        _, neg_ln, q_score, text = best
        norm_shown = [re.sub(r"\s+", " ", s.strip()) for s in already_shown_texts if s]
        redundant = (has_collection_or_values and q_score == 0) or any(
            text == ns or (len(text) >= 12 and text in ns) for ns in norm_shown
        )
        if not redundant:
            chosen = (-neg_ln, text)

    if chosen is None:
        return f"     note: {no_literal_tag}" if no_literal_tag else None
    ln_1b, text = chosen
    clipped = text[:97].rstrip() + "..." if len(text) > 100 else text
    suffix = f"  {no_literal_tag}" if no_literal_tag else ""
    return f"     match L{ln_1b}: {clipped}{suffix}"


def _should_intercept_search(args: list[str]) -> bool:
    if not args or args[0] != "search":
        return False
    passthrough_flags = {
        "--json-output",
        "--help",
        "-h",
        "--code-only",
        "--files-only",
        "--no-snippets",
    }
    if any(a in passthrough_flags for a in args[1:]):
        return False
    return True


def _run_search_roles(args: list[str]) -> int:
    sub_args = [REAL_BIN, "search", "--json-output"] + args[1:]
    proc = subprocess.run(sub_args, capture_output=True, text=True)
    if proc.returncode != 0:
        if proc.stdout:
            sys.stdout.write(proc.stdout)
        if proc.stderr:
            sys.stderr.write(proc.stderr)
        return proc.returncode

    raw = proc.stdout.strip()
    if not raw:
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        sys.stdout.write(proc.stdout)
        return 0

    revision = payload.get("revision")
    raw_results = payload.get("results") or []
    results: list[dict[str, Any]] = []
    for item in raw_results:
        rr = item.get("result") or {}
        sp = rr.get("sourcePosition") or {}
        st = rr.get("scoredText") or {}
        rel_path = sp.get("relativePath") or ""
        score = st.get("similarity")
        if not rel_path or score is None:
            continue
        results.append(
            {
                "path": rel_path,
                "score": float(score),
                "content": item.get("content"),
                "start_line": item.get("contentStartLine") or 1,
            }
        )

    if not results:
        print("No results found.")
        return 0

    project_root = _extract_project_path(args[1:])
    formatted = format_roles(
        results,
        project_root=project_root,
        top_k=_extract_limit(args[1:]),
        query=_extract_query_arg(args[1:]),
    )
    if revision:
        print(f"Searched revision: {revision[:7]}\n")
    print(formatted)
    return 0


def main() -> int:
    args = sys.argv[1:]
    if _should_intercept_search(args):
        return _run_search_roles(args)
    os.execv(REAL_BIN, [REAL_BIN] + args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
