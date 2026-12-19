"""Polyglot extractor: Tree-sitter CST with deterministic stdlib regex fallback (e.g. C# ABI v15)."""
from __future__ import annotations

import re
from collections.abc import Callable

from .schema import EdgeHint, EdgeTier, FileExtraction, NodeRec, compact_text

_PROVIDER = "builtin-core"
_CLASS_NODES = frozenset({
    "struct_item", "enum_item", "trait_item", "class_declaration",
    "interface_declaration", "record_declaration", "type_spec",
    "class_specifier", "struct_specifier", "type_definition",
})
_FUNC_NODES = frozenset({
    "function_item", "function_declaration", "method_declaration",
    "function_definition", "constructor_declaration", "method",
})
_DECL_WRAPPERS = frozenset({
    "function_declarator", "pointer_declarator", "reference_declarator",
    "parenthesized_declarator", "attributed_declarator",
})

_CS_JAVA_TYPE_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|abstract|sealed|static|partial|final|readonly|ref)\s+)*"
    r"(class|struct|interface|record|enum)\s+([A-Za-z_][A-Za-z0-9_]*)(?:<[^>]+>)?(?:\s*(?::|extends|implements)\s*([^{\n]+))?"
)
_CS_JAVA_METHOD_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|virtual|override|abstract|async|sealed|new|final)\s+)+"
    r"[A-Za-z_][A-Za-z0-9_<>,\[\].?*\s]*\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^;]*$"
)
_CS_JAVA_IMPORT_RE = re.compile(r"^\s*(?:using|import)\s+(?:static\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*;")
_RUST_DECL_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(struct|enum|trait|impl|fn)\s+([A-Za-z_][A-Za-z0-9_]*)")
_GO_DECL_RE = re.compile(r"^\s*(?:(type)\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:struct|interface)|(func)\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\()")
_CC_ATTR_RE = re.compile(r"__attribute__\s*\(\([^)]*\)\)\s*")
_CC_TYPEDEF_FN_RE = re.compile(r"^\s*typedef\b.*\(\s*\*\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)")
_CC_TYPE_RE = re.compile(r"^\s*(?:template\s*<[^>]+>\s*)?(class|struct)\s+([A-Za-z_][A-Za-z0-9_]*)")
_CC_FUNC_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_:*&<>\s]*\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\([^;]*\)\s*(?:const\s*)?(?:\{[^}]*\})?\s*\{?\s*$"
)
_RUBY_DECL_RE = re.compile(r"^\s*(class|module|def)\s+([A-Za-z_][A-Za-z0-9_.:!?=]*)")
_SKIP_CC_NAMES = frozenset({"if", "for", "while", "switch", "catch", "return", "else"})


def _find_decl_ident(node, depth: int = 0):
    if depth > 6:
        return None
    for child in node.children:
        if "identifier" in child.type or child.type == "name":
            return child
    for child in node.children:
        if child.type in _DECL_WRAPPERS and (found := _find_decl_ident(child, depth + 1)):
            return found
    return None


def _extract_ts(text: str, lang: str, parser) -> FileExtraction:
    out = FileExtraction(lang=lang)
    tree = parser.parse(text.encode("utf-8", errors="replace"))
    lines = text.splitlines()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if node.type in _CLASS_NODES or node.type in _FUNC_NODES:
            ident = _find_decl_ident(node)
            if ident is not None:
                name = ident.text.decode("utf-8", "replace").strip()
                s_ln, e_ln = node.start_point[0] + 1, node.end_point[0] + 1
                kind = "class" if node.type in _CLASS_NODES else "func"
                sig = compact_text(lines[s_ln - 1] if 0 < s_ln <= len(lines) else name)
                out.nodes.append(NodeRec(kind, name, name, sig, s_ln, max(s_ln, e_ln)))
        stack.extend(reversed(node.children))
    out.parse_error = bool(tree.root_node.has_error and not out.nodes)
    return out


def _cs_java_line(relpath: str, ln: int, raw: str, out: FileExtraction) -> None:
    if m := _CS_JAVA_IMPORT_RE.match(raw):
        out.edges.append(EdgeHint(f"file:{relpath}", f"sym:{m.group(1).split('.')[-1]}", "IMPORTS", EdgeTier.STATIC_AST, 0.85, _PROVIDER, ln))
        return
    if m := _CS_JAVA_TYPE_RE.match(raw):
        name = m.group(2)
        out.nodes.append(NodeRec("class", name, name, compact_text(raw), ln, ln))
        if m.group(3):
            for base in re.split(r",|\bimplements\b|\bextends\b", m.group(3)):
                bname = base.strip().split("<", 1)[0].split()[-1] if base.strip() else ""
                if bname and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", bname):
                    out.edges.append(EdgeHint(name, f"sym:{bname}", "INHERITS", EdgeTier.STATIC_AST, 0.90, _PROVIDER, ln))
        tail = raw.split("{", 1)[1] if "{" in raw else ""
        if tail and (mm := _CS_JAVA_METHOD_RE.match(tail)) and mm.group(1) not in _SKIP_CC_NAMES:
            out.nodes.append(NodeRec("method", mm.group(1), mm.group(1), compact_text(tail), ln, ln))
        return
    if (m := _CS_JAVA_METHOD_RE.match(raw)) and m.group(1) not in _SKIP_CC_NAMES:
        out.nodes.append(NodeRec("method", m.group(1), m.group(1), compact_text(raw), ln, ln))


def _cc_regex_line(ln: int, raw: str, out: FileExtraction) -> None:
    if m := _CC_TYPE_RE.match(raw):
        out.nodes.append(NodeRec("class", m.group(2), m.group(2), compact_text(raw), ln, ln))
    elif m := _CC_TYPEDEF_FN_RE.match(raw):
        out.nodes.append(NodeRec("class", m.group(1), m.group(1), compact_text(raw), ln, ln))
    elif (m := _CC_FUNC_RE.match(_CC_ATTR_RE.sub("", raw))) and m.group(1) not in _SKIP_CC_NAMES:
        out.nodes.append(NodeRec("func", m.group(1), m.group(1), compact_text(raw), ln, ln))


def _other_regex_line(lang: str, ln: int, raw: str, out: FileExtraction) -> None:
    if lang == "rust" and (m := _RUST_DECL_RE.match(raw)):
        kind = "func" if m.group(1) == "fn" else "class"
        out.nodes.append(NodeRec(kind, m.group(2), m.group(2), compact_text(raw), ln, ln))
    elif lang == "go" and (m := _GO_DECL_RE.match(raw)):
        kind = "class" if m.group(1) else "func"
        name = m.group(2) or m.group(4)
        out.nodes.append(NodeRec(kind, name, name, compact_text(raw), ln, ln))
    elif lang == "ruby" and (m := _RUBY_DECL_RE.match(raw)):
        kind = "func" if m.group(1) == "def" else "class"
        out.nodes.append(NodeRec(kind, m.group(2), m.group(2), compact_text(raw), ln, ln))
    elif lang in ("c", "cpp"):
        _cc_regex_line(ln, raw, out)


def extract_polyglot(
    relpath: str,
    text: str,
    lang: str,
    get_ts_parser: Callable[[str], object | None],
) -> FileExtraction:
    """Extract declarations via Tree-sitter when ABI-compatible, else deterministic regex fallback."""
    if parser := get_ts_parser(lang):
        return _extract_ts(text, lang, parser)
    out = FileExtraction(lang=lang)
    for ln, raw in enumerate(text.splitlines(), 1):
        if lang in ("csharp", "java"):
            _cs_java_line(relpath, ln, raw, out)
        else:
            _other_regex_line(lang, ln, raw, out)
    return out
