"""Python AST extractor with SyntaxError Tree-sitter/regex salvage."""
from __future__ import annotations

import ast
import re
from collections.abc import Callable

from .schema import EdgeHint, EdgeTier, EnvRec, FileExtraction, NodeRec, compact_text

_PROVIDER = "builtin-core"
_ROUTE_METHODS = frozenset({"get", "post", "put", "patch", "delete", "options", "head", "api_route"})
_PY_DECL_RE = re.compile(r"^([ \t]*)(?:async\s+)?(class|def)\s+([A-Za-z_][A-Za-z0-9_]*)\b(.*)$")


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
    ret = f" -> {ast.unparse(fn.returns)}" if fn.returns is not None else ""
    return compact_text(f"{prefix} {fn.name}({', '.join(parts)}){ret}")


def _route_decorator(dec: ast.AST) -> tuple[str, str] | None:
    if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
        return None
    verb = dec.func.attr.lower()
    if verb not in _ROUTE_METHODS or not dec.args:
        return None
    first = dec.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str) and first.value.startswith("/"):
        return verb.upper(), first.value
    return None


def _env_read_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            func_txt = ast.unparse(node.func)
            if func_txt in ("os.getenv", "os.environ.get", "environ.get", "getenv"):
                return first.value
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and ast.unparse(node.value) == "os.environ"
        and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, str)
    ):
        return node.slice.value
    return None


def _call_target_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _scan_body_calls_and_env(
    body: list[ast.stmt],
    scope_qual: str,
    edges: list[EdgeHint],
    envs: list[EnvRec],
    seen_calls: set[tuple[str, str, int]],
) -> None:
    for stmt in body:
        for node in ast.walk(stmt):
            if env_name := _env_read_name(node):
                ln = getattr(node, "lineno", 1)
                envs.append(EnvRec(ln, env_name, compact_text(ast.unparse(node))))
                edges.append(EdgeHint(scope_qual, f"env:{env_name}", "READS_ENV", EdgeTier.STATIC_AST, 0.95, _PROVIDER, ln))
            if isinstance(node, ast.Call):
                callee = _call_target_name(node)
                ln = getattr(node, "lineno", 1)
                if callee and callee not in ("print", "len", "str", "int", "float", "bool", "dict", "list", "set", "tuple"):
                    key = (scope_qual, callee, ln)
                    if key not in seen_calls:
                        seen_calls.add(key)
                        edges.append(EdgeHint(scope_qual, f"sym:{callee}", "CALLS", EdgeTier.HEURISTIC_REF, 0.55, _PROVIDER, ln))


def _record_imports(node: ast.stmt, file_qual: str, is_test: bool, edges: list[EdgeHint]) -> None:
    ln = getattr(node, "lineno", 1)
    if isinstance(node, ast.Import):
        for alias in node.names:
            edges.append(EdgeHint(file_qual, f"pymod:{alias.name}", "IMPORTS", EdgeTier.STATIC_AST, 0.95, _PROVIDER, ln))
            if is_test:
                edges.append(EdgeHint(file_qual, f"pymod:{alias.name}", "TESTS", EdgeTier.FRAMEWORK_GLUE, 0.85, _PROVIDER, ln))
    elif isinstance(node, ast.ImportFrom):
        prefix = "." * node.level
        mod = f"{prefix}{node.module or ''}"
        edges.append(EdgeHint(file_qual, f"pymod:{mod}", "IMPORTS", EdgeTier.STATIC_AST, 0.95, _PROVIDER, ln))
        if is_test:
            edges.append(EdgeHint(file_qual, f"pymod:{mod}", "TESTS", EdgeTier.FRAMEWORK_GLUE, 0.85, _PROVIDER, ln))


def _handle_class(
    node: ast.ClassDef,
    class_prefix: str,
    out: FileExtraction,
    visit_fn: Callable[[list[ast.stmt], str], None],
) -> None:
    cname = f"{class_prefix}.{node.name}" if class_prefix else node.name
    bases = [ast.unparse(b) for b in node.bases]
    sig = compact_text(f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}")
    out.nodes.append(NodeRec("class", node.name, cname, sig, node.lineno, node.end_lineno or node.lineno))
    for base in bases:
        bname = base.split("[", 1)[0].split(".")[-1]
        out.edges.append(EdgeHint(cname, f"sym:{bname}", "INHERITS", EdgeTier.STATIC_AST, 0.92, _PROVIDER, node.lineno, base))
    visit_fn(node.body, cname)


def _handle_func(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    class_prefix: str,
    out: FileExtraction,
    seen_calls: set[tuple[str, str, int]],
) -> None:
    kind = "method" if class_prefix else "func"
    fname = f"{class_prefix}.{node.name}" if class_prefix else node.name
    out.nodes.append(NodeRec(kind, node.name, fname, _sig_args(node), node.lineno, node.end_lineno or node.lineno))
    for dec in node.decorator_list:
        route = _route_decorator(dec)
        if route is not None:
            verb, path = route
            out.edges.append(EdgeHint(fname, f"route:{verb}:{path}", "EXPOSES_ROUTE", EdgeTier.FRAMEWORK_GLUE, 0.90, _PROVIDER, node.lineno))
    _scan_body_calls_and_env(node.body, fname, out.edges, out.envs, seen_calls)


def _record_const(node: ast.Assign | ast.AnnAssign, file_qual: str, out: FileExtraction) -> None:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    for tgt in targets:
        if isinstance(tgt, ast.Name) and tgt.id.isupper() and len(tgt.id) > 1:
            end_ln = node.end_lineno or node.lineno
            out.nodes.append(NodeRec("const", tgt.id, tgt.id, compact_text(ast.unparse(node)), node.lineno, end_ln))
            if env_name := _env_read_name(node.value):
                out.envs.append(EnvRec(node.lineno, env_name, compact_text(ast.unparse(node.value))))
                out.edges.append(EdgeHint(file_qual, f"env:{env_name}", "READS_ENV", EdgeTier.STATIC_AST, 0.95, _PROVIDER, node.lineno))


def _salvage_python_ts(text: str, parser) -> FileExtraction:
    out = FileExtraction(lang="python", parse_error=True)
    lines = text.splitlines()
    stack = [parser.parse(text.encode("utf-8", errors="replace")).root_node]
    seen: set[tuple[str, int]] = set()
    while stack:
        node = stack.pop()
        if node.type in ("class_definition", "function_definition"):
            ident = next((c for c in node.children if c.type == "identifier"), None)
            if ident is not None:
                name = ident.text.decode("utf-8", "replace")
                start_ln = node.start_point[0] + 1
                end_ln = node.end_point[0] + 1
                kind = "class" if node.type == "class_definition" else "func"
                sig = compact_text(lines[start_ln - 1] if 0 < start_ln <= len(lines) else name)
                out.nodes.append(NodeRec(kind, name, name, sig, start_ln, max(start_ln, end_ln)))
                seen.add((name, start_ln))
        stack.extend(reversed(node.children))
    # Merge regex salvage so declarations wrapped inside Tree-sitter ERROR nodes survive.
    for rec in _salvage_python_regex(text).nodes:
        if (rec.name, rec.start_line) not in seen:
            out.nodes.append(rec)
            seen.add((rec.name, rec.start_line))
    out.nodes.sort(key=lambda n: (n.start_line, n.name))
    return out


def _salvage_python_regex(text: str) -> FileExtraction:
    out = FileExtraction(lang="python", parse_error=True)
    for ln, raw in enumerate(text.splitlines(), 1):
        if m := _PY_DECL_RE.match(raw):
            kind = "class" if m.group(2) == "class" else "func"
            name = m.group(3)
            out.nodes.append(NodeRec(kind, name, name, compact_text(raw), ln, ln))
    return out


def extract_python(relpath: str, text: str, get_ts_parser: Callable[[str], object | None]) -> FileExtraction:
    """Parse Python via stdlib ast, salvaging declarations via Tree-sitter/regex on SyntaxError."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        parser = get_ts_parser("python")
        return _salvage_python_ts(text, parser) if parser is not None else _salvage_python_regex(text)

    out = FileExtraction(lang="python")
    file_qual = f"file:{relpath}"
    base_name = relpath.rsplit("/", 1)[-1]
    is_test = base_name.startswith("test_") or base_name.endswith("_test.py")
    seen_calls: set[tuple[str, str, int]] = set()

    def _visit(stmts: list[ast.stmt], class_prefix: str = "") -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.ClassDef):
                _handle_class(stmt, class_prefix, out, _visit)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _handle_func(stmt, class_prefix, out, seen_calls)
            elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                _record_imports(stmt, class_prefix or file_qual, is_test, out.edges)
            elif not class_prefix and isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                _record_const(stmt, file_qual, out)

    _visit(tree.body)
    return out
