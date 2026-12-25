"""CLI command handlers and parser for ae-graph (routes, schema, env, targets, doctor)."""
from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path

from .extractors import BuiltinCoreProvider, classify_lang, get_ts_parser
from .queries import (
    _cmd_graph_walk,
    _emit,
    _heal_zero_decl_defects,
    _load_node_meta,
    _log_tool_defect,
    _node_display,
    _owner_suffix,
    cmd_find,
    cmd_impact,
    cmd_map,
    normalize_repo_path,
    resolve_target_repo,
    set_query_context,
)
from .schema import NAME_TO_TIER, TIER_NAMES
from .store import DEFAULT_DB_REL, sync_graph


def _is_valid_edge_only_file(f_lang: str, f_err: int, raw_edges: str, fpath: Path) -> bool:
    if f_err or raw_edges in ("", "[]"):
        return False
    if f_lang in ("godot_tscn", "godot_project"):
        return True
    if f_lang == "gdscript" and fpath.is_file():
        try:
            lines = [
                ln.strip()
                for ln in fpath.read_text(encoding="utf-8", errors="replace").splitlines()
                if ln.strip() and not ln.lstrip().startswith("#")
            ]
        except OSError:
            return False
        return bool(lines) and all(ln.startswith(("@tool", "@icon", "extends ")) for ln in lines)
    return False


def _outline_empty_notice(
    scope,
    rel: str,
    raw_arg: str,
    inside_repo: bool,
    file_row: tuple[str, int, str] | None,
) -> str:
    if not inside_repo:
        return f"INFO: {raw_arg} is outside repo root {scope.repo_root} (pass --repo <repo>)"
    if scope.is_multi_repo_parent:
        return f"INFO: multi-repo workspace root indexes 0 files; pass --repo <repo> for {rel}"
    fpath = scope.repo_root / rel
    if not rel or not fpath.is_file() or fpath.stat().st_size <= 0:
        return f"INFO: no declarations indexed for {rel or raw_arg}"
    if file_row is None:
        return f"INFO: {rel} is excluded from repository index"
    f_lang, f_err, raw_edges = file_row
    if _is_valid_edge_only_file(f_lang, f_err, raw_edges, fpath):
        return f"INFO: no symbol declarations in {rel} (wiring/inheritance edges indexed)"
    if f_lang != "skip" and classify_lang(rel) is not None:
        _log_tool_defect(
            scope.repo_root,
            "ae-graph",
            "missing-symbol",
            f"0 declarations indexed for non-empty supported file ({rel})",
            ext=fpath.suffix.lower(),
            error_kind="zero_declarations",
        )
    return (
        f"WARN: no declarations indexed for {rel} (size={fpath.stat().st_size}B) — "
        "if code is present, fix extractor or log via tool_feedback.py"
    )


def cmd_outline(args: argparse.Namespace) -> int:
    orig_repo = Path(args.repo)
    repo_path = resolve_target_repo(orig_repo, args.relpath)
    conn, scope, counts = sync_graph(repo_path, db_path=Path(args.db) if args.db else None)
    rel, inside_repo = normalize_repo_path(conn, scope, args.relpath)
    owner = _owner_suffix(rel, scope) if rel else ""
    rows: list[str] = []
    items: list[dict] = []
    for nid, s_ln, e_ln, kind, qual, sig in conn.execute(
        "SELECT id, start_line, end_line, kind, qualname, sig FROM nodes WHERE path = ? ORDER BY start_line, qualname", (rel,)
    ):
        indeg = conn.execute("SELECT COUNT(*) FROM edges WHERE dst_id = ?", (nid,)).fetchone()[0]
        outdeg = conn.execute("SELECT COUNT(*) FROM edges WHERE src_id = ?", (nid,)).fetchone()[0]
        rows.append(f"{rel}:{s_ln}-{e_ln}\t{kind}\t{qual}\tin={indeg} out={outdeg}\t{sig}{owner}")
        items.append({"path": rel, "start_line": s_ln, "end_line": e_ln, "kind": kind, "name": qual, "in": indeg, "out": outdeg, "sig": sig})
    for ln, tgt, sig in conn.execute(
        "SELECT line, target, sig FROM targets WHERE path = ? ORDER BY line, target", (rel,)
    ):
        rows.append(f"{rel}:{ln}-{ln}\ttarget\t{tgt}\tin=0 out=0\t{sig}{owner}")
        items.append({"path": rel, "start_line": ln, "end_line": ln, "kind": "target", "name": tgt, "in": 0, "out": 0, "sig": sig})
    file_row = conn.execute("SELECT lang, parse_error, raw_edges FROM files WHERE path = ?", (rel,)).fetchone()
    conn.close()
    if rows:
        _heal_zero_decl_defects(
            [scope.repo_root, orig_repo],
            {
                f"0 declarations indexed for non-empty supported file ({rel})",
                f"0 declarations indexed for non-empty supported file ({Path(args.relpath).as_posix()})",
            },
        )
    else:
        rows.append(_outline_empty_notice(scope, rel, args.relpath, inside_repo, file_row))
    return _emit(scope, counts, rows, {"items": items}, args.json)


def cmd_routes(args: argparse.Namespace) -> int:
    conn, scope, counts = sync_graph(Path(args.repo), db_path=Path(args.db) if args.db else None)
    flt = (args.filter or "").lower()
    node_meta = _load_node_meta(conn)
    rows: list[str] = []
    items: list[dict] = []
    for src_id, dst_id, kind, tier, ln in conn.execute(
        "SELECT src_id, dst_id, kind, tier, callsite_line FROM edges "
        "WHERE kind IN ('EXPOSES_ROUTE', 'FETCHES_ROUTE', 'DECLARES_ENTRY', 'REGISTERS_AUTOLOAD', 'ATTACHES_SCRIPT', 'CONNECTS_SIGNAL') "
        "ORDER BY kind, src_id, callsite_line"
    ):
        text = f"{kind}\t{TIER_NAMES.get(tier, 'glue')}\t{_node_display(src_id, node_meta)} -> {dst_id} (:{ln})"
        if not flt or flt in text.lower():
            rows.append(text)
            items.append({"kind": kind, "tier": TIER_NAMES.get(tier, "glue"), "src": src_id, "dst": dst_id, "line": ln})
    conn.close()
    return _emit(scope, counts, rows[:50], {"items": items[:50]}, args.json)


def cmd_schema(args: argparse.Namespace) -> int:
    conn, scope, counts = sync_graph(Path(args.repo), db_path=Path(args.db) if args.db else None)
    flt = (args.filter or "").lower()
    rows = [
        f"{p}:{ln}\t{k}\t{n}\t{sig}"
        for p, ln, k, n, sig in conn.execute(
            "SELECT path, start_line, kind, name, sig FROM nodes WHERE kind IN ('table', 'view', 'index', 'type') ORDER BY kind, name, path"
        )
        if not flt or flt in n.lower() or flt in p.lower()
    ]
    conn.close()
    return _emit(scope, counts, rows[:50], {"items": rows[:50]}, args.json)


def cmd_doctor(args: argparse.Namespace) -> int:
    conn, scope, counts = sync_graph(Path(args.repo), db_path=Path(args.db) if args.db else None)
    active_langs = sorted({r[0] for r in conn.execute("SELECT DISTINCT lang FROM files WHERE lang != 'skip'")})
    conn.close()
    ts_status: dict[str, str] = {}
    for lang in active_langs:
        if lang in ("godot_project", "godot_tscn", "makefile"):
            ts_status[lang] = "builtin"
        else:
            ts_status[lang] = "tree-sitter" if get_ts_parser(lang) is not None else "stdlib-fallback"
    gc_removed = 0
    if args.gc:
        db_file = Path(args.db).resolve() if args.db else (scope.repo_root / DEFAULT_DB_REL).resolve()
        if db_file.is_file():
            c2 = sqlite3.connect(str(db_file))
            c2.execute("VACUUM")
            c2.close()
            gc_removed = 1
    rows = [
        f"PROVIDER {BuiltinCoreProvider.provider_id}={BuiltinCoreProvider.version} worktree={scope.is_worktree} worktrees={scope.worktree_count}",
        "PARSERS: " + (" ".join(f"{k}={v}" for k, v in ts_status.items()) or "none"),
    ]
    if counts["virtual_blobs"]:
        rows.append(f"SPARSE_VIRTUAL_BLOBS: {counts['virtual_blobs']}")
    if args.gc:
        rows.append(f"GC_VACUUMED: {gc_removed}")
    return _emit(scope, counts, rows, {"parsers": ts_status, "worktree_count": scope.worktree_count, "gc": gc_removed}, args.json)


def _cmd_simple_table(args: argparse.Namespace, table: str, name_col: str) -> int:
    conn, scope, counts = sync_graph(Path(args.repo), db_path=Path(args.db) if args.db else None)
    flt = (args.filter or "").lower()
    rows = [
        f"{name}\t{path}:{ln}"
        for path, ln, name in conn.execute(f"SELECT path, line, {name_col} FROM {table} ORDER BY {name_col}, path, line")
        if not flt or flt in name.lower() or flt in path.lower()
    ]
    conn.close()
    return _emit(scope, counts, rows[:50], {"items": rows[:50]}, args.json)


def _common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--repo", default=".")
    p.add_argument("--db", default=None)
    p.add_argument("--json", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ae-graph", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_map = sub.add_parser("map", help="Ranked architectural map / swarm brief slice")
    _common_args(p_map)
    p_map.add_argument("--focus", default=None)
    p_map.add_argument("--budget", type=int, default=350)
    p_map.add_argument("--limit", type=int, default=20)
    p_map.set_defaults(func=cmd_map)

    p_find = sub.add_parser("find", help="Token-normalized symbol, env, and target search")
    _common_args(p_find)
    p_find.add_argument("query")
    p_find.add_argument("--kind", default=None)
    p_find.add_argument("--lang", default=None)
    p_find.add_argument("--limit", type=int, default=25)
    p_find.set_defaults(func=cmd_find)

    p_out = sub.add_parser("outline", help="File declarations with spans and edge degrees")
    _common_args(p_out)
    p_out.add_argument("relpath")
    p_out.set_defaults(func=cmd_outline)

    for cmd_name, direction, desc in (
        ("callers", "in", "Inbound callers/references"),
        ("callees", "out", "Outbound callees/imports"),
        ("neighbors", "both", "Undirected graph neighbors"),
    ):
        p = sub.add_parser(cmd_name, help=desc)
        _common_args(p)
        p.add_argument("symbol")
        p.add_argument("--depth", type=int, default=1)
        p.add_argument("--min-tier", choices=tuple(NAME_TO_TIER), default="heuristic")
        p.set_defaults(func=lambda a, d=direction: _cmd_graph_walk(a, d))

    p_imp = sub.add_parser("impact", help="Transitive blast radius (defaults to tier<=glue)")
    _common_args(p_imp)
    p_imp.add_argument("target", nargs="?", default=None)
    p_imp.add_argument("--diff", nargs="?", const="", default=None)
    p_imp.add_argument("--max-hops", type=int, default=3)
    p_imp.add_argument("--min-tier", choices=tuple(NAME_TO_TIER), default="glue")
    p_imp.add_argument("--include-heuristic", action="store_true")
    p_imp.set_defaults(func=cmd_impact)

    for cmd_name, fn, desc in (
        ("routes", cmd_routes, "HTTP routes, entrypoints, autoloads, and scene wiring"),
        ("schema", cmd_schema, "SQL tables, views, indexes, and types"),
        ("env", lambda a: _cmd_simple_table(a, "env_reads", "env_name"), "Environment variable reads"),
        ("targets", lambda a: _cmd_simple_table(a, "targets", "target"), "Makefile targets"),
    ):
        p = sub.add_parser(cmd_name, help=desc)
        _common_args(p)
        p.add_argument("filter", nargs="?", default=None)
        p.set_defaults(func=fn)

    p_doc = sub.add_parser("doctor", help="Inspect providers, parser ABI, sparse blobs, and GC")
    _common_args(p_doc)
    p_doc.add_argument("--gc", action="store_true")
    p_doc.set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    _ = classify_lang
    args = build_parser().parse_args(argv)
    set_query_context(args.command, time.monotonic_ns())
    return args.func(args)
