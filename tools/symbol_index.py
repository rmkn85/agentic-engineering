#!/usr/bin/env python3
"""Incremental deterministic symbol, environment-read, and Makefile-target index."""
from __future__ import annotations

import argparse
import ast
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable

MIN_PYTHON = (3, 12)
if sys.version_info < MIN_PYTHON:
    raise SystemExit("symbol_index.py requires Python 3.12+")

SCHEMA_VERSION = "2"
DEFAULT_DB_REL = ".agent-cache/symbol-index.sqlite"
DEFAULT_LIMIT = 25
MAX_SIG_LEN = 120

_TOOLS_DIR = Path(__file__).resolve().parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))
from ae_graph.extractors_poly import extract_polyglot
from ae_graph.extractors_py import extract_python
from ae_graph.git_state import BatchBlobReader, _git_cmd, hash_file_blake2b

SKIP_DIRS = frozenset({
    ".git", ".agent-cache", ".worktrees", "__pycache__", "node_modules", ".venv", "venv",
})
SHELL_BUILTINS = frozenset({"LINENO", "PIPESTATUS", "PWD", "RANDOM", "SECONDS", "SHLVL"})
JS_KEYWORDS = frozenset({
    "if", "for", "while", "switch", "catch", "return", "typeof", "delete", "void",
    "await", "throw", "new", "else", "try", "finally", "do", "with", "super",
})
MAKE_SPECIAL_TARGETS = frozenset({
    ".PHONY", ".DEFAULT_GOAL", ".SUFFIXES", ".PRECIOUS", ".INTERMEDIATE", ".SECONDARY",
    ".SECONDEXPANSION", ".DELETE_ON_ERROR", ".IGNORE", ".LOW_RESOLUTION_TIME",
    ".SILENT", ".EXPORT_ALL_VARIABLES", ".NOTPARALLEL", ".ONESHELL", ".POSIX",
})


def _compact(text: str, limit: int = MAX_SIG_LEN) -> str:
    collapsed = " ".join(text.strip().split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 3] + "..."


POLYGLOT_EXTS = {
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".cs": "csharp",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".hpp": "cpp",
    ".rb": "ruby",
}
TS_PARSERS: dict[str, object] = {}


def _get_ts_parser(lang: str):
    if lang in TS_PARSERS:
        return TS_PARSERS[lang]
    try:
        from tree_sitter_language_pack import get_parser  # type: ignore[import-not-found]
        parser = get_parser(lang)
    except Exception:
        parser = None
    TS_PARSERS[lang] = parser
    return parser


def _classify_lang(rel: str, path: Path) -> str | None:
    name = Path(rel).name
    lower = name.lower()
    if name in ("Makefile", "GNUmakefile", "makefile") or lower.endswith(".mk"):
        return "makefile"
    suffix = Path(rel).suffix.lower()
    if suffix == ".py":
        return "py"
    if suffix == ".gd":
        return "gd"
    if suffix in (".mjs", ".js", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx"):
        return "js"
    if suffix == ".sh":
        return "sh"
    if suffix == ".sql":
        return "sql"
    if suffix in POLYGLOT_EXTS:
        return POLYGLOT_EXTS[suffix]
    if not suffix and path.is_file():
        try:
            with path.open("rb") as fh:
                head = fh.read(96)
            if head.startswith(b"#!") and (b"sh" in head or b"bash" in head):
                return "sh"
        except OSError:
            pass
    return None


def _parse_python(text: str) -> tuple[list[tuple[int, str, str, str]], list[tuple[int, str, str]], list[tuple[int, str, str]]]:
    symbols: list[tuple[int, str, str, str]] = []
    envs: list[tuple[int, str, str]] = []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        salvaged = extract_python("", text, _get_ts_parser)
        return [(n.start_line, n.kind, n.name, n.sig) for n in salvaged.nodes], envs, []

    lines = text.splitlines()

    def _sig_args(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        parts = [a.arg for a in fn.args.posonlyargs]
        if fn.args.posonlyargs:
            parts.append("/")
        parts.extend(a.arg for a in fn.args.args)
        if fn.args.vararg:
            parts.append(f"*{fn.args.vararg.arg}")
        elif fn.args.kwonlyargs:
            parts.append("*")
        parts.extend(a.arg for a in fn.args.kwonlyargs)
        if fn.args.kwarg:
            parts.append(f"**{fn.args.kwarg.arg}")
        prefix = "async def" if isinstance(fn, ast.AsyncFunctionDef) else "def"
        ret = f" -> {ast.unparse(fn.returns)}" if fn.returns is not None and hasattr(ast, "unparse") else ""
        return _compact(f"{prefix} {fn.name}({', '.join(parts)}){ret}")

    def _visit_body(stmts: list[ast.stmt], class_prefix: str = "") -> None:
        for node in stmts:
            if isinstance(node, ast.ClassDef):
                cname = f"{class_prefix}.{node.name}" if class_prefix else node.name
                bases = [ast.unparse(b) for b in node.bases] if hasattr(ast, "unparse") else []
                sig = _compact(f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}")
                symbols.append((node.lineno, "class", cname, sig))
                _visit_body(node.body, cname)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = "method" if class_prefix else "func"
                fname = f"{class_prefix}.{node.name}" if class_prefix else node.name
                symbols.append((node.lineno, kind, fname, _sig_args(node)))
            elif not class_prefix and isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name) and re.fullmatch(r"[A-Z][A-Z0-9_]*", target.id):
                        src_line = lines[node.lineno - 1] if 0 < node.lineno <= len(lines) else target.id
                        symbols.append((node.lineno, "const", target.id, _compact(src_line)))

    _visit_body(tree.body)

    imported_os_getenv = False
    imported_os_environ = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            names = {alias.name for alias in node.names}
            if "getenv" in names:
                imported_os_getenv = True
            if "environ" in names:
                imported_os_environ = True

    def _is_environ(expr: ast.AST) -> bool:
        if isinstance(expr, ast.Attribute) and expr.attr == "environ":
            return isinstance(expr.value, ast.Name) and expr.value.id == "os"
        return imported_os_environ and isinstance(expr, ast.Name) and expr.id == "environ"

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            is_getenv = (
                (isinstance(fn, ast.Attribute) and fn.attr == "getenv" and isinstance(fn.value, ast.Name) and fn.value.id == "os")
                or (isinstance(fn, ast.Attribute) and fn.attr == "get" and _is_environ(fn.value))
                or (imported_os_getenv and isinstance(fn, ast.Name) and fn.id == "getenv")
            )
            if is_getenv and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                envs.append((node.lineno, node.args[0].value, _compact(lines[node.lineno - 1])))
        elif isinstance(node, ast.Subscript) and _is_environ(node.value):
            slc = node.slice
            if isinstance(slc, ast.Constant) and isinstance(slc.value, str):
                envs.append((node.lineno, slc.value, _compact(lines[node.lineno - 1])))
        elif isinstance(node, ast.Compare):
            if (isinstance(node.left, ast.Constant) and isinstance(node.left.value, str)
                    and len(node.ops) == 1 and isinstance(node.ops[0], (ast.In, ast.NotIn))
                    and len(node.comparators) == 1 and _is_environ(node.comparators[0])):
                envs.append((node.lineno, node.left.value, _compact(lines[node.lineno - 1])))

    return symbols, envs, []


def _parse_gd(text: str) -> tuple[list[tuple[int, str, str, str]], list[tuple[int, str, str]], list[tuple[int, str, str]]]:
    symbols: list[tuple[int, str, str, str]] = []
    envs: list[tuple[int, str, str]] = []
    inner_classes: list[tuple[int, str]] = []

    for lineno, raw in enumerate(text.splitlines(), 1):
        code = raw.split("#", 1)[0]
        stripped = code.strip()
        if not stripped:
            continue
        indent = len(raw) - len(raw.lstrip(" \t"))
        while inner_classes and indent <= inner_classes[-1][0]:
            inner_classes.pop()

        if m := re.match(r"^class_name\s+([A-Za-z_]\w*)", stripped):
            symbols.append((lineno, "class", m.group(1), _compact(stripped)))
        elif m := re.match(r"^class\s+([A-Za-z_]\w*)", stripped):
            name = m.group(1)
            full = f"{inner_classes[-1][1]}.{name}" if inner_classes else name
            symbols.append((lineno, "class", full, _compact(stripped)))
            inner_classes.append((indent, full))
        elif m := re.match(r"^(?:static\s+)?func\s+([A-Za-z_]\w*)\s*\(", stripped):
            name = m.group(1)
            if inner_classes:
                symbols.append((lineno, "method", f"{inner_classes[-1][1]}.{name}", _compact(stripped)))
            else:
                symbols.append((lineno, "func", name, _compact(stripped)))
        elif m := re.match(r"^(?:static\s+)?const\s+([A-Za-z_]\w*)", stripped):
            symbols.append((lineno, "const", m.group(1), _compact(stripped)))
        elif m := re.match(r"^enum\s+([A-Za-z_]\w*)", stripped):
            symbols.append((lineno, "const", m.group(1), _compact(stripped)))
        elif m := re.match(r"^signal\s+([A-Za-z_]\w*)", stripped):
            symbols.append((lineno, "signal", m.group(1), _compact(stripped)))
        elif m := re.match(r"^(?:@export(?:_[a-z_]+)?(?:\([^)]*\))?\s+|export(?:\([^)]*\))?\s+)var\s+([A-Za-z_]\w*)", stripped):
            symbols.append((lineno, "export", m.group(1), _compact(stripped)))

        for em in re.finditer(r"OS\.(?:get|has)_environment\(\s*[\"']([^\"']+)[\"']\s*\)", code):
            envs.append((lineno, em.group(1), _compact(stripped)))

    return symbols, envs, []


def _strip_js_comments(text: str) -> str:
    """Replace JS/TS comments with spaces while keeping line breaks intact."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_quote: str | None = None
    while i < n:
        ch = text[i]
        if in_quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
        elif ch in ("'", '"', "`"):
            in_quote = ch
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            out.append("  ")
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            if i < n:
                out.append("  ")
                i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _parse_js(text: str) -> tuple[list[tuple[int, str, str, str]], list[tuple[int, str, str]], list[tuple[int, str, str]]]:
    symbols: list[tuple[int, str, str, str]] = []
    envs: list[tuple[int, str, str]] = []
    clean = _strip_js_comments(text)
    depth = 0
    class_stack: list[tuple[int, str]] = []

    for lineno, raw in enumerate(clean.splitlines(), 1):
        stripped = raw.strip()
        if not stripped:
            continue
        while class_stack and depth < class_stack[-1][0]:
            class_stack.pop()

        matched_decl = False
        if m := re.match(r"^(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)", stripped):
            cname = m.group(1)
            symbols.append((lineno, "class", cname, _compact(stripped.rstrip("{"))))
            if "{" in stripped:
                class_stack.append((depth + 1, cname))
            matched_decl = True
        elif m := re.match(r"^(?:export\s+)?(?:interface|enum|type)\s+([A-Za-z_$][\w$]*)", stripped):
            kind = "class" if stripped.startswith(("interface", "export interface")) else "const"
            symbols.append((lineno, kind, m.group(1), _compact(stripped.rstrip("{"))))
            matched_decl = True
        elif m := re.match(r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(", stripped):
            symbols.append((lineno, "func", m.group(1), _compact(stripped.rstrip("{"))))
            matched_decl = True
        elif m := re.match(r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>", stripped):
            symbols.append((lineno, "func", m.group(1), _compact(stripped.rstrip("{"))))
            matched_decl = True
        elif m := re.match(r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?function\b", stripped):
            symbols.append((lineno, "func", m.group(1), _compact(stripped.rstrip("{"))))
            matched_decl = True
        elif class_stack and depth == class_stack[-1][0]:
            if m := re.match(r"^(?:(?:public|private|protected|static|async|get|set)\s+)*([A-Za-z_$][\w$]*)\s*\([^;]*\)\s*(?::\s*[^{]+)?\{?", stripped):
                mname = m.group(1)
                if mname not in JS_KEYWORDS:
                    symbols.append((lineno, "method", f"{class_stack[-1][1]}.{mname}", _compact(stripped.rstrip("{"))))
                    matched_decl = True

        if not matched_decl:
            if m := re.match(r"^(?:export\s+)?const\s+([A-Z][A-Z0-9_]*)\s*(?::[^=]+)?=", stripped):
                symbols.append((lineno, "const", m.group(1), _compact(stripped)))
            elif m := re.match(r"^export\s+(?:const|let|var)\s+([A-Za-z_$][\w$]*)\b", stripped):
                symbols.append((lineno, "export", m.group(1), _compact(stripped)))
            elif m := re.match(r"^export\s+\{([^}]+)\}", stripped):
                for item in m.group(1).split(","):
                    part = item.strip().split()[-1]
                    if re.fullmatch(r"[A-Za-z_$][\w$]*", part):
                        symbols.append((lineno, "export", part, _compact(stripped)))
            elif m := re.match(r"^export\s+default\s+([A-Za-z_$][\w$]*)", stripped):
                symbols.append((lineno, "export", m.group(1), _compact(stripped)))
            elif m := re.match(r"^module\.exports(?:\.([A-Za-z_$][\w$]*))?\s*=", stripped):
                symbols.append((lineno, "export", m.group(1) or "default", _compact(stripped)))

        for em in re.finditer(r"process\.env\.([A-Za-z_][A-Za-z0-9_]*)", stripped):
            envs.append((lineno, em.group(1), _compact(stripped)))
        for em in re.finditer(r"process\.env\[\s*[\"']([^\"']+)[\"']\s*\]", stripped):
            envs.append((lineno, em.group(1), _compact(stripped)))

        depth += stripped.count("{") - stripped.count("}")
        if depth < 0:
            depth = 0

    return symbols, envs, []


def _parse_sh(text: str) -> tuple[list[tuple[int, str, str, str]], list[tuple[int, str, str]], list[tuple[int, str, str]]]:
    symbols: list[tuple[int, str, str, str]] = []
    envs: list[tuple[int, str, str]] = []
    assigned_local: set[str] = set()

    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.split("#", 1)[0].strip() if not raw.lstrip().startswith("#!") else ""
        if not stripped:
            continue
        if m := re.match(r"^(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\s*\)\s*\{?", stripped):
            symbols.append((lineno, "func", m.group(1), _compact(stripped.rstrip("{"))))
        elif m := re.match(r"^function\s+([A-Za-z_][\w-]*)\s*\{?", stripped):
            symbols.append((lineno, "func", m.group(1), _compact(stripped.rstrip("{"))))
        elif m := re.match(r"^(?:readonly|declare\s+-[rx]+|export)\s+([A-Z][A-Z0-9_]*)=", stripped):
            symbols.append((lineno, "const", m.group(1), _compact(stripped)))
            assigned_local.add(m.group(1))
        elif m := re.match(r"^export\s+([A-Za-z_]\w*)$", stripped):
            symbols.append((lineno, "export", m.group(1), _compact(stripped)))
        elif m := re.match(r"^([A-Z][A-Z0-9_]{2,})=", stripped):
            symbols.append((lineno, "const", m.group(1), _compact(stripped)))
            # Track assignments that don't themselves read an external env var with the same name.
            rhs = stripped.split("=", 1)[1]
            if not re.search(rf"\$\{{?{re.escape(m.group(1))}\b", rhs):
                assigned_local.add(m.group(1))

        for em in re.finditer(r"\$\{([A-Z][A-Z0-9_]{1,})(?:[^}]*)\}|\$([A-Z][A-Z0-9_]{2,})\b|printenv\s+([A-Z][A-Z0-9_]{1,})", stripped):
            name = em.group(1) or em.group(2) or em.group(3)
            if name in SHELL_BUILTINS:
                continue
            has_braced_default = em.group(1) is not None and re.search(rf"\$\{{{re.escape(name)}[:-]", stripped)
            if name not in assigned_local or has_braced_default or em.group(3):
                envs.append((lineno, name, _compact(stripped)))

    return symbols, envs, []


def _logical_make_lines(text: str) -> Iterable[tuple[int, str]]:
    buf = ""
    start_line = 1
    for lineno, line in enumerate(text.splitlines(), 1):
        if not buf:
            start_line = lineno
        if line.endswith("\\"):
            buf += line[:-1] + " "
        else:
            yield start_line, buf + line
            buf = ""
    if buf:
        yield start_line, buf


def _parse_makefile(text: str) -> tuple[list[tuple[int, str, str, str]], list[tuple[int, str, str]], list[tuple[int, str, str]]]:
    phony_lines: dict[str, int] = {}
    rules: dict[str, tuple[int, str]] = {}
    order: list[str] = []

    for lineno, raw in _logical_make_lines(text):
        if not raw.strip() or raw.lstrip().startswith("#") or raw.startswith("\t"):
            continue
        if re.match(r"^[A-Za-z0-9_.-]+\s*(?::|\+|\?)?=", raw):
            continue
        if m := re.match(r"^\.PHONY\s*:\s*(.*)$", raw):
            for name in m.group(1).split("#", 1)[0].split():
                if name and "$(" not in name:
                    phony_lines.setdefault(name, lineno)
            continue
        if m := re.match(r"^([^:#=\s][^:#=]*?)\s*:(?!=)(.*)$", raw):
            lhs = m.group(1).strip()
            rhs = m.group(2).split("#", 1)[0].split(";", 1)[0].strip()
            for tgt in lhs.split():
                if tgt in MAKE_SPECIAL_TARGETS or "$(" in tgt:
                    continue
                if tgt not in rules:
                    order.append(tgt)
                    rules[tgt] = (lineno, rhs)

    targets: list[tuple[int, str, str]] = []
    for tgt in order:
        lineno, rhs = rules[tgt]
        sig_parts = [".PHONY"] if tgt in phony_lines else []
        if rhs:
            sig_parts.append(f": {rhs}")
        targets.append((lineno, tgt, _compact(" ".join(sig_parts) or "rule")))
    for tgt, lineno in phony_lines.items():
        if tgt not in rules:
            targets.append((lineno, tgt, ".PHONY"))

    return [], [], targets


def _sql_node_name(node) -> str:
    for child in node.children:
        if child.type in ("object_reference", "identifier"):
            return child.text.decode("utf-8", "replace").strip()
    return ""


def _sql_table_cols(node) -> list[str]:
    cols: list[str] = []
    for child in node.children:
        if child.type == "column_definitions":
            for item in child.children:
                if item.type == "column_definition":
                    tok = item.text.decode("utf-8", "replace").strip().split()
                    if tok:
                        cols.append(tok[0])
    return cols


def _parse_sql_ts(text: str, parser) -> list[tuple[int, str, str, str]]:
    tree = parser.parse(text.encode("utf-8", "replace"))
    kind_map = {
        "create_table": "table",
        "create_view": "view",
        "create_materialized_view": "view",
        "create_index": "index",
        "create_function": "func",
        "create_type": "type",
    }
    symbols: list[tuple[int, str, str, str]] = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in kind_map:
            name = _sql_node_name(node)
            if name:
                line = node.start_point[0] + 1
                kind = kind_map[node.type]
                if node.type == "create_table":
                    cols = _sql_table_cols(node)
                    sig = _compact(f"CREATE TABLE {name}({', '.join(cols)})" if cols else f"CREATE TABLE {name}")
                else:
                    raw = node.text.decode("utf-8", "replace").splitlines()[0]
                    sig = _compact(raw)
                symbols.append((line, kind, name, sig))
            continue
        stack.extend(reversed(node.children))
    return symbols


def _parse_sql(text: str) -> tuple[list[tuple[int, str, str, str]], list[tuple[int, str, str]], list[tuple[int, str, str]]]:
    parser = _get_ts_parser("sql")
    if parser is not None:
        return _parse_sql_ts(text, parser), [], []
    symbols: list[tuple[int, str, str, str]] = []
    pat = re.compile(
        r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:MATERIALIZED\s+|UNIQUE\s+)?"
        r"(TABLE|VIEW|INDEX|FUNCTION|PROCEDURE|TYPE)\s+(?:IF\s+NOT\s+EXISTS\s+)?"
        r"([A-Za-z_\"`][A-Za-z0-9_.\"`]*)",
        re.I,
    )
    kind_alias = {"table": "table", "view": "view", "index": "index", "function": "func", "procedure": "func", "type": "type"}
    for lineno, line in enumerate(text.splitlines(), 1):
        if m := pat.match(line):
            kind = kind_alias[m.group(1).lower()]
            name = m.group(2).strip('"`')
            symbols.append((lineno, kind, name, _compact(line)))
    return symbols, [], []


def _parse_polyglot_ts(text: str, lang: str) -> tuple[list[tuple[int, str, str, str]], list[tuple[int, str, str]], list[tuple[int, str, str]]]:
    parser = _get_ts_parser(lang)
    if parser is None:
        ext = extract_polyglot("", text, lang, lambda _l: None)
        return [(n.start_line, n.kind, n.name, n.sig) for n in ext.nodes], [], []
    class_nodes = frozenset({"struct_item", "enum_item", "trait_item", "class_declaration", "interface_declaration", "type_spec", "class_specifier", "struct_specifier"})
    func_nodes = frozenset({"function_item", "function_declaration", "method_declaration", "function_definition", "method"})
    symbols: list[tuple[int, str, str, str]] = []
    lines = text.splitlines()
    stack = [parser.parse(text.encode("utf-8", "replace")).root_node]
    while stack:
        node = stack.pop()
        if node.type in class_nodes or node.type in func_nodes:
            ident = next((c for c in node.children if "identifier" in c.type or c.type == "name"), None)
            if ident is not None:
                name = ident.text.decode("utf-8", "replace").strip()
                ln = node.start_point[0] + 1
                kind = "class" if node.type in class_nodes else "func"
                sig = _compact(lines[ln - 1] if 0 < ln <= len(lines) else name)
                symbols.append((ln, kind, name, sig))
        stack.extend(reversed(node.children))
    return symbols, [], []


def _classify_lang_bytes(rel: str, head: bytes) -> str | None:
    name = Path(rel).name
    lower = name.lower()
    if name in ("Makefile", "GNUmakefile", "makefile") or lower.endswith(".mk"):
        return "makefile"
    suffix = Path(rel).suffix.lower()
    if suffix == ".py":
        return "py"
    if suffix == ".gd":
        return "gd"
    if suffix in (".mjs", ".js", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx"):
        return "js"
    if suffix == ".sh":
        return "sh"
    if suffix == ".sql":
        return "sql"
    if suffix in POLYGLOT_EXTS:
        return POLYGLOT_EXTS[suffix]
    if not suffix and head.startswith(b"#!") and (b"sh" in head[:96] or b"bash" in head[:96]):
        return "sh"
    return None


def parse_bytes(rel: str, data: bytes) -> tuple[str, list[tuple[int, str, str, str]], list[tuple[int, str, str]], list[tuple[int, str, str]]] | None:
    lang = _classify_lang_bytes(rel, data[:96])
    if lang is None or b"\0" in data[:8192]:
        return None
    text = data.decode("utf-8", errors="replace")
    if lang == "py":
        syms, envs, tgts = _parse_python(text)
    elif lang == "gd":
        syms, envs, tgts = _parse_gd(text)
    elif lang == "js":
        syms, envs, tgts = _parse_js(text)
    elif lang == "sh":
        syms, envs, tgts = _parse_sh(text)
    elif lang == "sql":
        syms, envs, tgts = _parse_sql(text)
    elif lang == "makefile":
        syms, envs, tgts = _parse_makefile(text)
    else:
        syms, envs, tgts = _parse_polyglot_ts(text, lang)
    return lang, syms, envs, tgts


def parse_file(rel: str, path: Path) -> tuple[str, list[tuple[int, str, str, str]], list[tuple[int, str, str]], list[tuple[int, str, str]]] | None:
    if _classify_lang(rel, path) is None:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return parse_bytes(rel, data)


def _git_tracked_state(repo: Path) -> tuple[bool, dict[str, str], set[str]]:
    proc = _git_cmd(repo, "ls-files", "-s", "-z")
    if proc.returncode != 0:
        return False, {}, set()
    blobs: dict[str, str] = {}
    for rec in proc.stdout.split(b"\0"):
        if not rec or b"\t" not in rec:
            continue
        meta, path_b = rec.split(b"\t", 1)
        parts = meta.split(b" ")
        if len(parts) < 3 or parts[0] in (b"120000", b"160000"):
            continue
        rel = os.fsdecode(path_b)
        blobs.setdefault(rel, parts[1].decode("ascii", errors="replace"))
    dirty_proc = _git_cmd(repo, "diff-files", "--name-only", "-z")
    dirty = {os.fsdecode(p) for p in dirty_proc.stdout.split(b"\0") if p} if dirty_proc.returncode == 0 else set()
    untr_proc = _git_cmd(repo, "ls-files", "-o", "--exclude-standard", "-z")
    if untr_proc.returncode == 0:
        for p in untr_proc.stdout.split(b"\0"):
            if not p:
                continue
            rel = os.fsdecode(p)
            if rel.startswith((".agent-cache/", ".worktrees/")) or rel.endswith((".sqlite", ".sqlite-wal", ".sqlite-shm")):
                continue
            blobs.setdefault(rel, "")
            dirty.add(rel)
    return True, blobs, dirty


def _walk_files(repo: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for root, dirs, names in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            p = Path(root) / name
            if p.is_symlink():
                continue
            rel = p.relative_to(repo).as_posix()
            files[rel] = ""
    return files


def _resolve_db(repo: Path, db_arg: str | None) -> Path:
    if not db_arg:
        return (repo / DEFAULT_DB_REL).resolve()
    p = Path(db_arg)
    return p.resolve() if p.is_absolute() else (repo / p).resolve()


def _init_db(conn: sqlite3.Connection) -> None:
    cur_ver = None
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        cur_ver = row[0] if row else None
    except sqlite3.OperationalError:
        cur_ver = None
    if cur_ver != SCHEMA_VERSION:
        conn.executescript("""
            DROP TABLE IF EXISTS symbols;
            DROP TABLE IF EXISTS env_reads;
            DROP TABLE IF EXISTS targets;
            DROP TABLE IF EXISTS files;
            DROP TABLE IF EXISTS meta;
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE files (
                path TEXT PRIMARY KEY,
                blob_sha TEXT NOT NULL,
                dirty INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                size INTEGER NOT NULL,
                lang TEXT NOT NULL
            );
            CREATE TABLE symbols (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL,
                line INTEGER NOT NULL,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                sig TEXT NOT NULL
            );
            CREATE TABLE env_reads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL,
                line INTEGER NOT NULL,
                env_name TEXT NOT NULL,
                expr TEXT NOT NULL
            );
            CREATE TABLE targets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL,
                line INTEGER NOT NULL,
                target TEXT NOT NULL,
                sig TEXT NOT NULL
            );
            CREATE INDEX idx_symbols_path ON symbols(path);
            CREATE INDEX idx_symbols_name ON symbols(name);
            CREATE INDEX idx_env_path ON env_reads(path);
            CREATE INDEX idx_env_name ON env_reads(env_name);
            CREATE INDEX idx_targets_path ON targets(path);
            CREATE INDEX idx_targets_name ON targets(target);
        """)
        conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))


def _write_parsed_file(conn: sqlite3.Connection, rel: str, store_blob: str, is_dirty: int, mtime_ns: int, fsize: int, parsed) -> int:
    for tbl in ("symbols", "env_reads", "targets"):
        conn.execute(f"DELETE FROM {tbl} WHERE path = ?", (rel,))
    if parsed is None:
        conn.execute(
            "INSERT OR REPLACE INTO files(path, blob_sha, dirty, mtime_ns, size, lang) VALUES (?, ?, ?, ?, ?, 'skip')",
            (rel, store_blob, is_dirty, mtime_ns, fsize),
        )
        return 0
    lang, syms, envs, tgts = parsed
    conn.execute(
        "INSERT OR REPLACE INTO files(path, blob_sha, dirty, mtime_ns, size, lang) VALUES (?, ?, ?, ?, ?, ?)",
        (rel, store_blob, is_dirty, mtime_ns, fsize, lang),
    )
    if syms:
        conn.executemany(
            "INSERT INTO symbols(path, line, kind, name, sig) VALUES (?, ?, ?, ?, ?)",
            [(rel, ln, k, nm, sg) for ln, k, nm, sg in syms],
        )
    if envs:
        conn.executemany(
            "INSERT INTO env_reads(path, line, env_name, expr) VALUES (?, ?, ?, ?)",
            [(rel, ln, en, ex) for ln, en, ex in envs],
        )
    if tgts:
        conn.executemany(
            "INSERT INTO targets(path, line, target, sig) VALUES (?, ?, ?, ?)",
            [(rel, ln, tg, sg) for ln, tg, sg in tgts],
        )
    return 1


def sync_index(repo: Path, db_path: Path) -> tuple[sqlite3.Connection, dict[str, int]]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    _init_db(conn)

    is_git, tracked, dirty = _git_tracked_state(repo)
    if not is_git:
        tracked = _walk_files(repo)
        dirty = set(tracked.keys())

    existing = {
        row[0]: (row[1], row[2], row[3], row[4], row[5])
        for row in conn.execute("SELECT path, blob_sha, dirty, mtime_ns, size, lang FROM files")
    }

    updated = 0
    cached = 0
    indexed_files = 0

    with conn, BatchBlobReader(repo) as blob_reader:
        for stale in set(existing) - set(tracked):
            for tbl in ("symbols", "env_reads", "targets", "files"):
                conn.execute(f"DELETE FROM {tbl} WHERE path = ?", (stale,))
            updated += 1

        for rel, blob_sha in tracked.items():
            is_dirty = 1 if rel in dirty else 0
            rec = existing.get(rel)
            c_blob, c_dirty, _c_mtime, c_size, c_lang = rec if rec is not None else (None, None, None, None, None)
            file_path = repo / rel

            if rec is not None and is_dirty == 0 and c_dirty == 0 and c_blob == blob_sha:
                cached += 1
                if c_lang != "skip":
                    indexed_files += 1
                continue

            if not file_path.is_file():
                if is_dirty == 0 and blob_sha:
                    data = blob_reader.read_blob(blob_sha)
                    if data is not None:
                        indexed_files += _write_parsed_file(conn, rel, blob_sha, 0, 0, len(data), parse_bytes(rel, data))
                        updated += 1
                        continue
                if rec is None or c_size != -1 or c_blob != blob_sha or c_dirty != is_dirty:
                    indexed_files += _write_parsed_file(conn, rel, blob_sha, is_dirty, 0, -1, None)
                    updated += 1
                else:
                    cached += 1
                continue

            try:
                st = file_path.stat()
                mtime_ns, fsize = st.st_mtime_ns, st.st_size
                store_blob = hash_file_blake2b(file_path) if is_dirty == 1 else blob_sha
            except OSError:
                continue

            if rec is not None and is_dirty == 1 and c_dirty == 1 and c_blob == store_blob:
                cached += 1
                if c_lang != "skip":
                    indexed_files += 1
                continue

            indexed_files += _write_parsed_file(conn, rel, store_blob, is_dirty, mtime_ns, fsize, parse_file(rel, file_path))
            updated += 1

    counts = {
        "files": indexed_files,
        "symbols": conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0],
        "env": conn.execute("SELECT COUNT(*) FROM env_reads").fetchone()[0],
        "targets": conn.execute("SELECT COUNT(*) FROM targets").fetchone()[0],
        "updated": updated,
        "cached": cached,
    }
    return conn, counts


def _kind_filter(kind: str | None) -> tuple[str, ...] | None:
    if not kind:
        return None
    if kind == "func":
        return ("func", "method")
    if kind == "signal":
        return ("signal", "export")
    return (kind,)


def cmd_build(args: argparse.Namespace) -> int:
    t0 = time.monotonic()
    repo = Path(args.repo).resolve()
    db_path = _resolve_db(repo, args.db)
    conn, counts = sync_index(repo, db_path)
    conn.close()
    ms = int(round((time.monotonic() - t0) * 1000))
    print(
        f"INDEX_OK files={counts['files']} symbols={counts['symbols']} "
        f"env={counts['env']} targets={counts['targets']} "
        f"updated={counts['updated']} cached={counts['cached']} ms={ms}"
    )
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    db_path = _resolve_db(repo, args.db)
    conn, _ = sync_index(repo, db_path)
    q = args.query.lower()
    kinds = _kind_filter(args.kind)
    rows: list[tuple[int, str, int, str, str, str]] = []

    def _rank(name: str) -> int:
        low = name.lower()
        if low == q:
            return 0
        if low.startswith(q):
            return 1
        return 2

    if kinds is None or any(k in ("func", "method", "class", "const", "signal", "export", "table", "view", "index", "type") for k in kinds):
        for path, line, kind, name, sig in conn.execute("SELECT path, line, kind, name, sig FROM symbols"):
            if kinds and kind not in kinds:
                continue
            if not q or q in name.lower() or q in sig.lower() or q in path.lower():
                rows.append((_rank(name), path, line, kind, name, sig))

    if kinds is None or "env" in kinds:
        for path, line, env_name, expr in conn.execute("SELECT path, line, env_name, expr FROM env_reads"):
            if not q or q in env_name.lower() or q in path.lower():
                rows.append((_rank(env_name), path, line, "env", env_name, expr))

    if kinds is None or "target" in kinds:
        for path, line, target, sig in conn.execute("SELECT path, line, target, sig FROM targets"):
            if not q or q in target.lower() or q in path.lower():
                rows.append((_rank(target), path, line, "target", target, sig))

    conn.close()
    rows.sort(key=lambda r: (r[0], r[1], r[2], r[4]))
    limit = max(1, args.limit)
    for _, path, line, kind, name, sig in rows[:limit]:
        print(f"{path}:{line}\t{kind}\t{name}\t{sig}")
    if len(rows) > limit:
        print(f"+{len(rows) - limit} more")
    return 0


def cmd_outline(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    rel = Path(args.relpath).as_posix()
    if (repo / rel).resolve() == repo or not (repo / rel).is_file():
        print(f"symbol_index: missing file: {args.relpath}", file=sys.stderr)
        return 1
    db_path = _resolve_db(repo, args.db)
    conn, _ = sync_index(repo, db_path)
    items: list[tuple[int, str, str, str]] = []
    for line, kind, name, sig in conn.execute("SELECT line, kind, name, sig FROM symbols WHERE path = ?", (rel,)):
        items.append((line, kind, name, sig))
    for line, env_name, expr in conn.execute("SELECT line, env_name, expr FROM env_reads WHERE path = ?", (rel,)):
        items.append((line, "env", env_name, expr))
    for line, target, sig in conn.execute("SELECT line, target, sig FROM targets WHERE path = ?", (rel,)):
        items.append((line, "target", target, sig))
    conn.close()
    items.sort(key=lambda r: (r[0], r[1], r[2]))
    for line, kind, name, sig in items:
        print(f"{rel}:{line}\t{kind}\t{name}\t{sig}")
    return 0


def cmd_env(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    db_path = _resolve_db(repo, args.db)
    conn, _ = sync_index(repo, db_path)
    flt = (args.filter or "").lower()
    rows = [
        (env_name, f"{path}:{line}")
        for path, line, env_name in conn.execute("SELECT path, line, env_name FROM env_reads ORDER BY env_name, path, line")
        if not flt or flt in env_name.lower() or flt in path.lower()
    ]
    conn.close()
    for env_name, loc in rows:
        print(f"{env_name}\t{loc}")
    return 0


def cmd_targets(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    db_path = _resolve_db(repo, args.db)
    conn, _ = sync_index(repo, db_path)
    flt = (args.filter or "").lower()
    rows = [
        (target, f"{path}:{line}")
        for path, line, target in conn.execute("SELECT path, line, target FROM targets ORDER BY target, path, line")
        if not flt or flt in target.lower() or flt in path.lower()
    ]
    conn.close()
    for target, loc in rows:
        print(f"{target}\t{loc}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Build or incrementally update symbol index")
    p_build.add_argument("--repo", default=".")
    p_build.add_argument("--db", default=None)
    p_build.set_defaults(func=cmd_build)

    p_find = sub.add_parser("find", help="Search symbols, env reads, and targets")
    p_find.add_argument("--repo", default=".")
    p_find.add_argument("--db", default=None)
    p_find.add_argument("query")
    p_find.add_argument("--kind", choices=("func", "method", "class", "const", "signal", "export", "table", "view", "index", "type", "env", "target"))
    p_find.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    p_find.set_defaults(func=cmd_find)

    p_out = sub.add_parser("outline", help="Print compact symbol outline of one file")
    p_out.add_argument("--repo", default=".")
    p_out.add_argument("--db", default=None)
    p_out.add_argument("relpath")
    p_out.set_defaults(func=cmd_outline)

    p_env = sub.add_parser("env", help="List environment variable reads")
    p_env.add_argument("--repo", default=".")
    p_env.add_argument("--db", default=None)
    p_env.add_argument("filter", nargs="?", default=None)
    p_env.set_defaults(func=cmd_env)

    p_tgt = sub.add_parser("targets", help="List Makefile targets")
    p_tgt.add_argument("--repo", default=".")
    p_tgt.add_argument("--db", default=None)
    p_tgt.add_argument("filter", nargs="?", default=None)
    p_tgt.set_defaults(func=cmd_targets)

    return parser


def _maybe_reexec_toolchain(argv: list[str]) -> int | None:
    if os.environ.get("AE_SYMBOL_INDEX_REEXEC") == "1" or "--no-reexec" in argv:
        return None
    try:
        import tree_sitter_language_pack  # noqa: F401
        return None
    except ImportError:
        pass
    try:
        tools_dir = Path(__file__).resolve().parent
        if str(tools_dir) not in sys.path:
            sys.path.insert(0, str(tools_dir))
        import toolchain
        repo_idx = argv.index("--repo") + 1 if "--repo" in argv else -1
        repo_arg = Path(argv[repo_idx]) if 0 <= repo_idx < len(argv) else Path(".")
        info = toolchain.doctor(repo=repo_arg)
        bin_dir = info.get("bin_dir")
        venv_py = Path(bin_dir).parent / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python") if bin_dir else None
        ae_py = str(venv_py) if venv_py and venv_py.is_file() else info.get("ae_python")
        if info.get("ready") and ae_py and Path(ae_py).is_file():
            env = {**os.environ, "AE_SYMBOL_INDEX_REEXEC": "1"}
            return subprocess.run([ae_py, str(Path(__file__).resolve()), *argv], env=env, check=False).returncode
    except Exception:
        return None
    return None


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if argv is None:
        reexec = _maybe_reexec_toolchain(raw_argv)
        if reexec is not None:
            return reexec
    clean_argv = [a for a in raw_argv if a != "--no-reexec"]
    parser = build_parser()
    args = parser.parse_args(clean_argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
