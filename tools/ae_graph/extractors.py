"""Built-in multi-language CST/AST provider with GDScript, JS/TS/TSX, C#, SQL, Make, and Godot glue."""
from __future__ import annotations

import re
from pathlib import Path

from .extractors_poly import extract_polyglot
from .extractors_py import extract_python
from .schema import (
    EdgeHint,
    EdgeTier,
    EnvRec,
    FileExtraction,
    NodeRec,
    TargetRec,
    compact_text,
)

_PROVIDER = "builtin-core"
_TS_PARSERS: dict[str, object | None] = {}
_EXT_LANG: dict[str, str] = {
    ".py": "python",
    ".gd": "gdscript",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".jsx": "tsx",
    ".cs": "csharp",
    ".sql": "sql",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".hpp": "cpp",
    ".rb": "ruby",
    ".sh": "bash",
}
_MAKE_SPECIAL = frozenset({
    ".PHONY", ".DEFAULT_GOAL", ".SUFFIXES", ".PRECIOUS", ".INTERMEDIATE",
    ".SECONDARY", ".SECONDEXPANSION", ".DELETE_ON_ERROR", ".IGNORE", ".SILENT",
})
_GD_CLASS_RE = re.compile(r"^\s*class_name\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_GD_INNER_CLASS_RE = re.compile(r"^\s*class\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s+extends\s+([^\s:#]+))?\s*:")
_GD_EXT_RE = re.compile(r"^\s*extends\s+([^\s#]+)")
_GD_SIG_RE = re.compile(r"^\s*signal\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_GD_ENUM_RE = re.compile(r"^\s*enum\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_GD_EXP_RE = re.compile(r"^\s*@export[^\n]*?\bvar\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_GD_TOP_VAR_RE = re.compile(r"^(?:@(?:onready|warning_ignore(?:\([^)]*\))?)\s+)*(?:static\s+)?var\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_GD_FUNC_RE = re.compile(r"^\s*(?:static\s+)?func\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_GD_CONST_RE = re.compile(r"^\s*const\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_GD_PRELOAD_RE = re.compile(r'(?:preload|load)\(\s*["\']([^"\']+)["\']\s*\)')
_GD_ENV_RE = re.compile(r'OS\.get_environment\(\s*["\']([A-Za-z0-9_]+)["\']')
_GD_TYPE_REF_RE = re.compile(r"(?::|->|\bis)\s+([A-Z][A-Za-z0-9_]*)\b")
_GD_STATIC_REF_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\.(?:new|[a-z_][A-Za-z0-9_]*)\s*\(")
_GD_CALL_RE = re.compile(r"\b([a-z_][A-Za-z0-9_]*)\s*\(")
_GD_SKIP_TYPES = frozenset({
    "Node", "Node2D", "Node3D", "Control", "Object", "RefCounted", "Resource",
    "PackedScene", "String", "StringName", "Array", "Dictionary", "Vector2",
    "Vector3", "Vector4", "Transform2D", "Transform3D", "Basis", "Quaternion",
    "Color", "Rect2", "AABB", "Plane", "Callable", "Signal", "Variant", "OS",
    "Engine", "Input", "Time", "DirAccess", "FileAccess", "JSON", "Marshalls",
    "Math", "PhysicsServer3D", "RenderingServer", "PackedStringArray",
    "PackedByteArray", "PackedInt32Array", "PackedFloat32Array",
    "PackedVector2Array", "PackedVector3Array", "Error", "Mesh",
    "MeshInstance3D", "Camera3D", "Skeleton3D", "Skin", "Shader", "Material",
    "StandardMaterial3D", "Texture2D", "Image",
})
_GD_SKIP_CALLS = frozenset({
    "if", "elif", "for", "while", "match", "return", "func", "preload", "load",
    "print", "prints", "printt", "printerr", "push_error", "push_warning",
    "assert", "range", "len", "str", "int", "float", "bool", "abs", "absf",
    "absi", "min", "max", "minf", "maxf", "clamp", "clampf", "lerp", "lerpf",
    "round", "floor", "ceil", "sqrt", "sin", "cos", "tan", "atan2", "deg_to_rad",
    "rad_to_deg", "is_finite", "is_nan", "is_inf", "is_instance_valid", "typeof",
    "super", "await", "yield", "has", "get", "set", "size", "append", "push_back",
    "push_front", "pop_back", "is_empty", "keys", "values", "duplicate", "clear",
    "erase", "find", "slice", "split", "strip_edges", "begins_with", "ends_with",
    "replace", "join", "format",
})
_JS_IMPORT_RE = re.compile(r"""(?:import\s+(?:[^'"]+\s+from\s+)?|require\(\s*)["']([^"']+)["']""")
_JS_CLASS_RE = re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)(?:\s+extends\s+([A-Za-z_$][A-Za-z0-9_.$]*))?")
_JS_FUNC_RE = re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s+([A-Za-z_$][A-Za-z0-9_$]*)")
_JS_ARROW_RE = re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>")
_JS_ENV_RE = re.compile(r"""process\.env(?:\.([A-Z_][A-Z0-9_]*)|\[\s*["']([A-Z_][A-Z0-9_]*)["']\s*\])""")
_TSCN_EXT_RE = re.compile(r'^\[ext_resource\b([^\]]+)\]')
_TSCN_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')
_TSCN_CONN_RE = re.compile(r'^\[connection\b([^\]]+)\]')
_SH_FUNC_RE = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*\)\s*\{")
_SH_ENV_RE = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)(?::[-=?+])?")
_SQL_CREATE_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:MATERIALIZED\s+|UNIQUE\s+)?"
    r"(TABLE|VIEW|INDEX|FUNCTION|PROCEDURE|TYPE)\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"([A-Za-z_\"`][A-Za-z0-9_.\"`]*)",
    re.IGNORECASE,
)


def classify_lang(relpath: str, head_bytes: bytes = b"") -> str | None:
    name = Path(relpath).name
    if name == "project.godot":
        return "godot_project"
    if name in ("Makefile", "GNUmakefile", "makefile") or name.lower().endswith(".mk"):
        return "makefile"
    suffix = Path(relpath).suffix.lower()
    if suffix == ".tscn":
        return "godot_tscn"
    if suffix in _EXT_LANG:
        return _EXT_LANG[suffix]
    if not suffix and head_bytes.startswith(b"#!") and (b"sh" in head_bytes[:96] or b"bash" in head_bytes[:96]):
        return "bash"
    return None


def get_ts_parser(lang: str):
    if lang in _TS_PARSERS:
        return _TS_PARSERS[lang]
    parser = None
    try:
        from tree_sitter_language_pack import get_parser  # type: ignore[import-not-found]
        parser = get_parser(lang)
    except (ImportError, KeyError, LookupError, OSError, RuntimeError, ValueError):
        parser = None
    _TS_PARSERS[lang] = parser
    return parser


def _extract_gd_ts_funcs(text: str, parser) -> tuple[list[NodeRec], bool]:
    tree = parser.parse(text.encode("utf-8", errors="replace"))
    lines = text.splitlines()
    has_err = tree.root_node.has_error
    nodes: list[NodeRec] = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type == "function_definition":
            ident = next((c for c in node.children if c.type == "name"), None)
            if ident is not None:
                name = ident.text.decode("utf-8", "replace")
                s_ln, e_ln = node.start_point[0] + 1, node.end_point[0] + 1
                sig = compact_text(lines[s_ln - 1] if 0 < s_ln <= len(lines) else name)
                nodes.append(NodeRec("func", name, name, sig, s_ln, max(s_ln, e_ln)))
        stack.extend(reversed(node.children))
    return nodes, has_err


def _gd_script_hint(raw_target: str) -> str:
    tgt = raw_target.strip("\"'")
    if tgt.startswith("res://"):
        return f"res:{tgt}"
    if "/" in tgt or tgt.endswith((".gd", ".tscn")):
        return f"gdrel:{tgt}"
    return f"sym:{tgt}"


def _extract_gd_line(
    file_qual: str,
    ln: int,
    raw: str,
    ts_funcs: dict[tuple[str, int], NodeRec],
    out: FileExtraction,
) -> None:
    if m := _GD_CLASS_RE.match(raw):
        out.nodes.append(NodeRec("class", m.group(1), m.group(1), compact_text(raw), ln, ln))
    elif m := _GD_INNER_CLASS_RE.match(raw):
        out.nodes.append(NodeRec("class", m.group(1), m.group(1), compact_text(raw), ln, ln))
        if m.group(2):
            out.edges.append(EdgeHint(m.group(1), _gd_script_hint(m.group(2)), "INHERITS", EdgeTier.STATIC_AST, 0.92, _PROVIDER, ln))
    elif m := _GD_EXT_RE.match(raw):
        out.edges.append(EdgeHint(file_qual, _gd_script_hint(m.group(1)), "INHERITS", EdgeTier.STATIC_AST, 0.92, _PROVIDER, ln))
    elif m := _GD_SIG_RE.match(raw):
        out.nodes.append(NodeRec("signal", m.group(1), m.group(1), compact_text(raw), ln, ln))
    elif m := _GD_ENUM_RE.match(raw):
        out.nodes.append(NodeRec("type", m.group(1), m.group(1), compact_text(raw), ln, ln))
    elif m := _GD_EXP_RE.match(raw):
        out.nodes.append(NodeRec("export", m.group(1), m.group(1), compact_text(raw), ln, ln))
    elif m := _GD_TOP_VAR_RE.match(raw):
        out.nodes.append(NodeRec("var", m.group(1), m.group(1), compact_text(raw), ln, ln))
    elif m := _GD_CONST_RE.match(raw):
        out.nodes.append(NodeRec("const", m.group(1), m.group(1), compact_text(raw), ln, ln))
    elif (m := _GD_FUNC_RE.match(raw)) and (m.group(1), ln) not in ts_funcs:
        out.nodes.append(NodeRec("func", m.group(1), m.group(1), compact_text(raw), ln, ln))
    for res in _GD_PRELOAD_RE.findall(raw):
        if res.startswith("uid://"):
            continue
        hint = f"res:{res}" if res.startswith("res://") else f"gdrel:{res}"
        out.edges.append(EdgeHint(file_qual, hint, "IMPORTS", EdgeTier.STATIC_AST, 0.95, _PROVIDER, ln))
    for env_name in _GD_ENV_RE.findall(raw):
        out.envs.append(EnvRec(ln, env_name, compact_text(raw)))
        out.edges.append(EdgeHint(file_qual, f"env:{env_name}", "READS_ENV", EdgeTier.STATIC_AST, 0.95, _PROVIDER, ln))


def _next_gd_func(raw: str, cur_func: str) -> str:
    stripped = raw.strip()
    if not stripped or stripped.startswith(("#", "@")) or raw.startswith((" ", "\t")):
        return cur_func
    m = _GD_FUNC_RE.match(raw)
    return m.group(1) if m else ""


def _extract_gd_type_refs(src: str, ln: int, code: str, out: FileExtraction) -> None:
    for tname in dict.fromkeys((*_GD_TYPE_REF_RE.findall(code), *_GD_STATIC_REF_RE.findall(code))):
        if tname not in _GD_SKIP_TYPES:
            out.edges.append(EdgeHint(src, f"sym:{tname}", "REFERENCES", EdgeTier.STATIC_AST, 0.90, _PROVIDER, ln))


def _extract_gd_refs(file_qual: str, ln: int, raw: str, cur_func: str, out: FileExtraction) -> None:
    code = raw.split("#", 1)[0]
    if _GD_CLASS_RE.match(code) or _GD_INNER_CLASS_RE.match(code) or _GD_EXT_RE.match(code):
        return
    src = cur_func or file_qual
    _extract_gd_type_refs(src, ln, code, out)
    if _GD_FUNC_RE.match(code):
        return
    for cname in dict.fromkeys(_GD_CALL_RE.findall(code)):
        if cname not in _GD_SKIP_CALLS and cname != cur_func:
            out.edges.append(EdgeHint(src, f"sym:{cname}", "CALLS", EdgeTier.HEURISTIC_REF, 0.60, _PROVIDER, ln))


def _extract_gd(relpath: str, text: str) -> FileExtraction:
    out = FileExtraction(lang="gdscript")
    file_qual = f"file:{relpath}"
    ts_funcs: dict[tuple[str, int], NodeRec] = {}
    ts_has_err = False
    if parser := get_ts_parser("gdscript"):
        fn_list, ts_has_err = _extract_gd_ts_funcs(text, parser)
        ts_funcs = {(n.name, n.start_line): n for n in fn_list}
        out.nodes.extend(fn_list)
    cur_func = ""
    for ln, raw in enumerate(text.splitlines(), 1):
        _extract_gd_line(file_qual, ln, raw, ts_funcs, out)
        cur_func = _next_gd_func(raw, cur_func)
        _extract_gd_refs(file_qual, ln, raw, cur_func, out)
    # Bundled gdscript grammar lags newer engine syntax; warn whenever no declarations salvaged.
    out.parse_error = bool(ts_has_err and not out.nodes)
    return out


def _extract_js_ts_spans(text: str, lang: str) -> tuple[list[NodeRec], bool]:
    parser = get_ts_parser(lang)
    if parser is None:
        return [], False
    tree = parser.parse(text.encode("utf-8", errors="replace"))
    lines = text.splitlines()
    decl_types = frozenset({
        "class_declaration", "interface_declaration", "type_alias_declaration",
        "function_declaration", "method_definition", "enum_declaration",
    })
    nodes: list[NodeRec] = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in decl_types:
            ident = next((c for c in node.children if c.type in ("identifier", "type_identifier", "property_identifier")), None)
            if ident is not None:
                name = ident.text.decode("utf-8", "replace")
                s_ln, e_ln = node.start_point[0] + 1, node.end_point[0] + 1
                kind = "class" if node.type in ("class_declaration", "interface_declaration", "enum_declaration") else ("type" if node.type == "type_alias_declaration" else ("method" if node.type == "method_definition" else "func"))
                sig = compact_text(lines[s_ln - 1] if 0 < s_ln <= len(lines) else name)
                nodes.append(NodeRec(kind, name, name, sig, s_ln, max(s_ln, e_ln)))
        stack.extend(reversed(node.children))
    return nodes, tree.root_node.has_error


def _extract_js_ts(relpath: str, text: str, lang: str) -> FileExtraction:
    out = FileExtraction(lang=lang)
    file_qual = f"file:{relpath}"
    ts_nodes, out.parse_error = _extract_js_ts_spans(text, lang)
    seen = {(n.name, n.start_line) for n in ts_nodes}
    out.nodes.extend(ts_nodes)
    for ln, raw in enumerate(text.splitlines(), 1):
        if m := _JS_CLASS_RE.match(raw):
            if (m.group(1), ln) not in seen:
                out.nodes.append(NodeRec("class", m.group(1), m.group(1), compact_text(raw), ln, ln))
            if m.group(2):
                out.edges.append(EdgeHint(m.group(1), f"sym:{m.group(2).split('.')[-1]}", "INHERITS", EdgeTier.STATIC_AST, 0.90, _PROVIDER, ln))
        elif (
            ((m := _JS_FUNC_RE.match(raw)) or (m := _JS_ARROW_RE.match(raw)))
            and (m.group(1), ln) not in seen
        ):
            out.nodes.append(NodeRec("func", m.group(1), m.group(1), compact_text(raw), ln, ln))
        for spec in _JS_IMPORT_RE.findall(raw):
            out.edges.append(EdgeHint(file_qual, f"jsmod:{spec}", "IMPORTS", EdgeTier.STATIC_AST, 0.94, _PROVIDER, ln))
        for g1, g2 in _JS_ENV_RE.findall(raw):
            env_name = g1 or g2
            out.envs.append(EnvRec(ln, env_name, compact_text(raw)))
            out.edges.append(EdgeHint(file_qual, f"env:{env_name}", "READS_ENV", EdgeTier.STATIC_AST, 0.94, _PROVIDER, ln))
    return out


def _extract_godot_project(relpath: str, text: str) -> FileExtraction:
    out = FileExtraction(lang="godot_project")
    file_qual = f"file:{relpath}"
    section = ""
    for ln, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        if "=" not in line or line.startswith(";"):
            continue
        key, val = (p.strip() for p in line.split("=", 1))
        unq = val.strip('"').lstrip("*")
        if key == "run/main_scene" and unq.startswith("res://"):
            out.edges.append(EdgeHint(file_qual, f"res:{unq}", "DECLARES_ENTRY", EdgeTier.FRAMEWORK_GLUE, 0.95, _PROVIDER, ln))
        elif section == "autoload" and unq.startswith("res://"):
            out.nodes.append(NodeRec("const", key, f"autoload:{key}", f"autoload {key} = {unq}", ln, ln))
            out.edges.append(EdgeHint(f"autoload:{key}", f"res:{unq}", "REGISTERS_AUTOLOAD", EdgeTier.FRAMEWORK_GLUE, 0.95, _PROVIDER, ln))
    return out


def _extract_godot_tscn(relpath: str, text: str) -> FileExtraction:
    out = FileExtraction(lang="godot_tscn")
    file_qual = f"file:{relpath}"
    for ln, raw in enumerate(text.splitlines(), 1):
        if m := _TSCN_EXT_RE.match(raw):
            attrs = dict(_TSCN_ATTR_RE.findall(m.group(1)))
            path = attrs.get("path", "")
            kind_type = attrs.get("type", "")
            if path.startswith("res://") and kind_type == "Script":
                out.edges.append(EdgeHint(file_qual, f"res:{path}", "ATTACHES_SCRIPT", EdgeTier.FRAMEWORK_GLUE, 0.95, _PROVIDER, ln))
            elif path.startswith("res://") and kind_type == "PackedScene":
                out.edges.append(EdgeHint(file_qual, f"res:{path}", "INSTANTIATES_SCENE", EdgeTier.FRAMEWORK_GLUE, 0.93, _PROVIDER, ln))
        elif m := _TSCN_CONN_RE.match(raw):
            attrs = dict(_TSCN_ATTR_RE.findall(m.group(1)))
            sig_name, method = attrs.get("signal", ""), attrs.get("method", "")
            if sig_name and method:
                out.edges.append(EdgeHint(file_qual, f"sym:{method}", "CONNECTS_SIGNAL", EdgeTier.FRAMEWORK_GLUE, 0.86, _PROVIDER, ln, sig_name))
    return out


def _extract_makefile(relpath: str, text: str) -> FileExtraction:
    out = FileExtraction(lang="makefile")
    file_qual = f"file:{relpath}"
    for ln, raw in enumerate(text.splitlines(), 1):
        if raw.startswith(("\t", "#")) or not raw.strip():
            continue
        if m := re.match(r"^\s*export\s+([A-Z_][A-Z0-9_]*)\b", raw):
            out.edges.append(EdgeHint(file_qual, f"env:{m.group(1)}", "EXPORTS_ENV", EdgeTier.FRAMEWORK_GLUE, 0.90, _PROVIDER, ln))
        elif m := re.match(r"^([^:#=\s][^:#=]*?)\s*:(?!=)(.*)$", raw):
            rhs = m.group(2).split("#", 1)[0].strip()
            for tgt in m.group(1).split():
                if tgt not in _MAKE_SPECIAL and "$(" not in tgt:
                    out.targets.append(TargetRec(ln, tgt, compact_text(f": {rhs}" if rhs else "rule")))
    return out


def _extract_bash(relpath: str, text: str) -> FileExtraction:
    out = FileExtraction(lang="bash")
    file_qual = f"file:{relpath}"
    for ln, raw in enumerate(text.splitlines(), 1):
        if raw.lstrip().startswith("#"):
            continue
        if m := _SH_FUNC_RE.match(raw):
            out.nodes.append(NodeRec("func", m.group(1), m.group(1), compact_text(raw), ln, ln))
        for env_name in _SH_ENV_RE.findall(raw):
            if env_name not in ("HOME", "PATH", "PWD", "LINENO", "SHLVL"):
                out.envs.append(EnvRec(ln, env_name, compact_text(raw)))
                out.edges.append(EdgeHint(file_qual, f"env:{env_name}", "READS_ENV", EdgeTier.STATIC_AST, 0.90, _PROVIDER, ln))
    return out


def _extract_sql(text: str) -> FileExtraction:
    out = FileExtraction(lang="sql")
    kind_alias = {"table": "table", "view": "view", "index": "index", "function": "func", "procedure": "func", "type": "type"}
    cur_table = ""
    for ln, raw in enumerate(text.splitlines(), 1):
        if m := _SQL_CREATE_RE.match(raw):
            name = m.group(2).strip('"`')
            kind = kind_alias[m.group(1).lower()]
            if kind == "table":
                cur_table = name
            else:
                cur_table = ""
            out.nodes.append(NodeRec(kind, name, f"sql:{name}", compact_text(raw), ln, ln))
        if fk := re.search(r"\bREFERENCES\s+([A-Za-z_][A-Za-z0-9_.]*)", raw, re.IGNORECASE):
            src_tbl = cur_table or "unknown"
            out.edges.append(EdgeHint(f"sql:{src_tbl}", f"sql:table:{fk.group(1)}", "FOREIGN_KEY", EdgeTier.STATIC_AST, 0.90, _PROVIDER, ln))
    return out


class BuiltinCoreProvider:
    """Default zero-daemon offline GraphProvider using stdlib + locked tree-sitter grammars."""

    provider_id = _PROVIDER
    version = "2.5"

    def supports(self, relpath: str, head_bytes: bytes = b"") -> str | None:
        return classify_lang(relpath, head_bytes)

    def extract_file(self, relpath: str, data: bytes, lang: str) -> FileExtraction:
        if b"\0" in data[:8192]:
            return FileExtraction(lang="skip")
        text = data.decode("utf-8", errors="replace")
        if lang == "python":
            return extract_python(relpath, text, get_ts_parser)
        if lang == "gdscript":
            return _extract_gd(relpath, text)
        if lang in ("javascript", "typescript", "tsx"):
            return _extract_js_ts(relpath, text, lang)
        if lang == "godot_project":
            return _extract_godot_project(relpath, text)
        if lang == "godot_tscn":
            return _extract_godot_tscn(relpath, text)
        if lang == "makefile":
            return _extract_makefile(relpath, text)
        if lang == "bash":
            return _extract_bash(relpath, text)
        if lang == "sql":
            return _extract_sql(text)
        return extract_polyglot(relpath, text, lang, get_ts_parser)
