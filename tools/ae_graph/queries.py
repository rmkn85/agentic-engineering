"""Query layer for ae-graph: mandatory SCOPE header, Turn-0 map verification, and 10 CLI verbs."""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import sqlite3
import sys
import time
from collections import deque
from pathlib import Path

from .git_state import _git_cmd, _is_multi_repo_parent, read_head_fast, synced_label
from .linker import (
    compute_pagerank,
    is_test_path,
    is_vendor_or_minified,
    load_top_symbols,
)
from .schema import NAME_TO_TIER, TIER_NAMES, EdgeTier, ScopeInfo, split_ident_tokens
from .store import DEFAULT_DB_REL, sync_graph

_QUERY_CTX: dict[str, str | int] = {}


def set_query_context(cmd: str, start_ns: int) -> None:
    """Record active CLI subcommand and start timestamp for query telemetry."""
    _QUERY_CTX["cmd"] = cmd
    _QUERY_CTX["start_ns"] = start_ns


def _record_graph_telemetry(scope: ScopeInfo, counts: dict[str, int], hits: int) -> None:
    cmd = _QUERY_CTX.get("cmd")
    start_ns = _QUERY_CTX.get("start_ns")
    _QUERY_CTX.clear()
    if not isinstance(cmd, str) or not cmd or not isinstance(start_ns, int):
        return
    try:
        ae_root = Path(__file__).resolve().parents[2]
        tools_dir = str(ae_root / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import telemetry_log

        elapsed_ms = (time.monotonic_ns() - start_ns) // 1_000_000
        telemetry_log.record_event(
            scope.repo_root,
            "ae_graph",
            "query",
            {
                "subcommand": cmd,
                "elapsed_ms": elapsed_ms,
                "hits": hits,
                "indexed": counts.get("indexed_files", 0),
                "dirty": counts.get("dirty", 0),
                "parse_errors": counts.get("parse_errors", 0),
                "virtual_blobs": counts.get("virtual_blobs", 0),
            },
            ae_root=ae_root,
        )
    except (ImportError, OSError, ValueError):
        pass


def format_scope_line(scope: ScopeInfo, counts: dict[str, int]) -> str:
    return (
        f"SCOPE repo={scope.repo_name} branch={scope.branch} head={scope.short_head} "
        f"root={scope.repo_root} indexed={counts['indexed_files']}/{counts['tracked_total']} "
        f"dirty={counts['dirty']} untracked={counts['untracked']} "
        f"parse_errors={counts['parse_errors']}"
    )


def _owner_suffix(rel: str, scope: ScopeInfo) -> str:
    src = synced_label(rel, scope.synced_sources)
    return f" [SYNCED_FROM {src}]" if src else ""


def _warn_footer(counts: dict[str, int]) -> list[str]:
    notes: list[str] = []
    if counts.get("parse_errors", 0) > 0:
        notes.append(f"WARN: parse_errors={counts['parse_errors']} (CST/regex salvage active; run doctor)")
    if counts.get("virtual_blobs", 0) > 0:
        notes.append(f"INFO: virtual_blobs={counts['virtual_blobs']} read from git cat-file --batch")
    return notes


def _emit(scope: ScopeInfo, counts: dict[str, int], rows: list[str], payload: dict, as_json: bool) -> int:
    _record_graph_telemetry(scope, counts, len(rows))
    if as_json:
        print(json.dumps({"scope": {
            "repo": scope.repo_name, "branch": scope.branch, "head": scope.head_sha,
            "root": str(scope.repo_root), "is_worktree": scope.is_worktree,
            **counts,
        }, **payload}, separators=(",", ":")))
        return 0
    print(format_scope_line(scope, counts))
    for line in rows:
        print(line)
    for note in _warn_footer(counts):
        print(note)
    return 0


def _resolve_min_tier(raw: str | None, default: EdgeTier = EdgeTier.HEURISTIC_REF) -> int:
    if not raw:
        return int(default)
    return int(NAME_TO_TIER[raw.lower()])


def _node_display(node_id: str, node_meta: dict[str, tuple[str, int, str, str]]) -> str:
    if node_id in node_meta:
        path, ln, kind, qual = node_meta[node_id]
        return f"{path}:{ln}\t{kind}\t{qual}"
    if node_id.startswith("file:"):
        rel = node_id[5:]
        return f"{rel}:1\tfile\t{rel}"
    return f"-\thub\t{node_id}"


def _load_node_meta(conn: sqlite3.Connection) -> dict[str, tuple[str, int, str, str]]:
    return {
        nid: (path, ln, kind, qual)
        for nid, path, ln, kind, qual in conn.execute("SELECT id, path, start_line, kind, qualname FROM nodes")
    }


_SEED_PREFIXES = ("file:", "node:", "route:", "sql:", "env:", "autoload:")


def resolve_target_repo(repo_arg: Path, raw_target: str | None) -> Path:
    """Resolve child git repo when `--repo` is a multi-repo parent and target points into a child checkout."""
    if not raw_target or raw_target == "diff" or raw_target.startswith(_SEED_PREFIXES):
        return repo_arg
    cand_repo = repo_arg.resolve(strict=False)
    if read_head_fast(cand_repo)[0] != "nogit" or not _is_multi_repo_parent(cand_repo):
        return repo_arg
    p = Path(raw_target)
    if p.is_absolute():
        cand = p.resolve(strict=False)
    elif (Path.cwd() / p).exists():
        cand = (Path.cwd() / p).resolve(strict=False)
    else:
        cand = (cand_repo / p).resolve(strict=False)
    if cand.is_relative_to(cand_repo) and cand != cand_repo:
        parts = cand.relative_to(cand_repo).parts
        cur = cand_repo
        for part in (parts if cand.is_dir() else parts[:-1]):
            cur = cur / part
            if read_head_fast(cur)[0] != "nogit":
                return cur
    if cand.exists():
        start = cand if cand.is_dir() else cand.parent
        for anc in (start, *start.parents):
            if anc == cand_repo:
                break
            if read_head_fast(anc)[0] != "nogit":
                return anc
    return repo_arg


def normalize_repo_path(conn: sqlite3.Connection, scope: ScopeInfo, raw_path: str) -> tuple[str, bool]:
    """Normalize `raw_path` (absolute, `./`, `../`, or subdir-relative) to `(repo_rel_posix, inside_repo)`."""
    p = Path(raw_path)
    if p.is_absolute():
        for cand in (Path(os.path.abspath(p)), p.resolve(strict=False)):
            if cand.is_relative_to(scope.repo_root):
                rel = cand.relative_to(scope.repo_root).as_posix()
                return ("" if rel == "." else rel), True
        return p.as_posix(), False
    norm = posixpath.normpath(p.as_posix())
    if norm == ".":
        return "", True
    if norm == ".." or norm.startswith("../"):
        for base in (Path.cwd(), scope.repo_root):
            cand = (base / p).resolve(strict=False)
            if cand.is_relative_to(scope.repo_root):
                rel = cand.relative_to(scope.repo_root).as_posix()
                return ("" if rel == "." else rel), True
        return norm, False
    if conn.execute("SELECT 1 FROM files WHERE path = ?", (norm,)).fetchone() is not None or (scope.repo_root / norm).exists():
        return norm, True
    cwd_cand = (Path.cwd() / p).resolve(strict=False)
    if cwd_cand.is_relative_to(scope.repo_root):
        cwd_rel = cwd_cand.relative_to(scope.repo_root).as_posix()
        if cwd_rel != "." and (
            conn.execute("SELECT 1 FROM files WHERE path = ?", (cwd_rel,)).fetchone() is not None
            or cwd_cand.exists()
        ):
            return cwd_rel, True
    return norm, True


def _match_seeds(conn: sqlite3.Connection, target: str, scope: ScopeInfo | None = None) -> list[str]:
    if target.startswith(_SEED_PREFIXES):
        if target.startswith("file:") and scope is not None:
            rel, inside = normalize_repo_path(conn, scope, target[5:])
            return [f"file:{rel}"] if inside and rel else [target]
        return [target]
    if scope is not None:
        norm, inside = normalize_repo_path(conn, scope, target)
    else:
        norm, inside = Path(target).as_posix(), True
    if inside and norm:
        f_row = conn.execute("SELECT path FROM files WHERE path = ?", (norm,)).fetchone()
        if f_row is not None:
            ids = [f"file:{norm}"]
            ids.extend(r[0] for r in conn.execute("SELECT id FROM nodes WHERE path = ?", (norm,)))
            return ids
    exact = [r[0] for r in conn.execute("SELECT id FROM nodes WHERE qualname = ? OR name = ?", (target, target))]
    if exact:
        return exact
    low = f"%{target.lower()}%"
    return [r[0] for r in conn.execute("SELECT id FROM nodes WHERE lower(qualname) LIKE ? OR lower(path) LIKE ? LIMIT 20", (low, low))]


def _diff_paths(scope: ScopeInfo, ref: str | None) -> set[str]:
    if not scope.is_git:
        return set()
    args = ["diff", "--name-only", ref, "--"] if ref else ["diff-files", "--name-only", "-z"]
    proc = _git_cmd(scope.repo_root, *args)
    if proc.returncode != 0:
        return set()
    if ref:
        paths = {p.strip() for p in proc.stdout.decode("utf-8", errors="replace").splitlines() if p.strip()}
    else:
        paths = {p.decode("utf-8", errors="replace") for p in proc.stdout.split(b"\0") if p}
    untr = _git_cmd(scope.repo_root, "ls-files", "-o", "--exclude-standard", "-z")
    if untr.returncode == 0:
        paths.update(
            p for p in (b.decode("utf-8", errors="replace") for b in untr.stdout.split(b"\0") if b)
            if not p.startswith((".agent-cache/", ".worktrees/"))
        )
    return paths


def cmd_map(args: argparse.Namespace) -> int:
    repo_path = resolve_target_repo(Path(args.repo), args.focus)
    conn, scope, counts = sync_graph(repo_path, db_path=Path(args.db) if args.db else None)
    focus_files: set[str] | None = None
    if args.focus == "diff":
        focus_files = _diff_paths(scope, None)
    elif args.focus:
        focus_files = set()
        for sid in _match_seeds(conn, args.focus, scope):
            if sid.startswith("file:"):
                focus_files.add(sid[5:])
            elif sid.startswith("node:") and "::" in sid:
                focus_files.add(sid[5:].split("::", 1)[0])
    ranks = compute_pagerank(conn, focus_files=focus_files) if focus_files else dict(conn.execute("SELECT path, score FROM pagerank"))
    top_syms = load_top_symbols(conn, include_lines=True)
    ordered = sorted(ranks.items(), key=lambda kv: (-kv[1], kv[0]))
    if not focus_files:
        ordered = [(p, s) for p, s in ordered if not is_vendor_or_minified(p)]
    char_budget = max(120, args.budget * 4)
    used = 0
    rows: list[str] = []
    items: list[dict] = []
    for path, score in ordered[: args.limit]:
        syms = ",".join(top_syms.get(path, []))
        line = f"{path}\t{score:.4f}\t{syms}{_owner_suffix(path, scope)}"
        if rows and used + len(line) + 1 > char_budget:
            rows.append(f"+{len(ordered) - len(rows)} more")
            break
        rows.append(line)
        items.append({"path": path, "score": round(score, 5), "symbols": top_syms.get(path, []), "synced_from": synced_label(path, scope.synced_sources)})
        used += len(line) + 1
    conn.close()
    return _emit(scope, counts, rows, {"items": items}, args.json)


def _fts_query(query: str) -> str:
    toks = split_ident_tokens(query).split()
    return " AND ".join(f'"{t}"*' for t in toks) if toks else ""


def _match_node_rank(nid: str, name: str, qual: str, path: str, toks: str, q_low: str, q_toks: set[str], fts_ids: set[str]) -> int | None:
    n_low = name.lower()
    if n_low == q_low:
        return 0
    if n_low.startswith(q_low):
        return 1
    if q_low in qual.lower() or q_low in path.lower():
        return 2
    if nid in fts_ids or (q_toks and q_toks.issubset(set(toks.split()))):
        return 3
    return None


def _collect_extra_find(conn: sqlite3.Connection, q_low: str, kind_filter: str | None) -> list[tuple[int, str, int, str, str, str]]:
    extras: list[tuple[int, str, int, str, str, str]] = []
    if not kind_filter or kind_filter == "env":
        for path, ln, env_name, expr in conn.execute("SELECT path, line, env_name, expr FROM env_reads"):
            if q_low in env_name.lower() or q_low in path.lower():
                extras.append((1 if env_name.lower() == q_low else 2, path, ln, "env", env_name, expr))
    if not kind_filter or kind_filter == "target":
        for path, ln, target, sig in conn.execute("SELECT path, line, target, sig FROM targets"):
            if q_low in target.lower() or q_low in path.lower():
                extras.append((1 if target.lower() == q_low else 2, path, ln, "target", target, sig))
    return extras


def _heal_zero_decl_defects(roots: list[Path], details: set[str]) -> None:
    try:
        tools_dir = str(Path(__file__).resolve().parents[1])
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from tool_feedback import INCIDENTS_REL, list_tool_defects, resolve_tool_defect

        seen: set[Path] = set()
        for root in roots:
            resolved_root = root.resolve(strict=False)
            if resolved_root in seen or not (resolved_root / INCIDENTS_REL).is_file():
                continue
            seen.add(resolved_root)
            for row in list_tool_defects(resolved_root):
                if row.get("tool") == "ae-graph" and row.get("detail") in details and row.get("id"):
                    resolve_tool_defect(
                        resolved_root,
                        str(row["id"]),
                        "Declarations indexed cleanly by ae-graph outline",
                    )
    except (ImportError, OSError, ValueError):
        pass


def _log_tool_defect(
    root: Path,
    tool: str,
    symptom: str,
    detail: str,
    *,
    ext: str = "",
    error_kind: str = "",
) -> None:
    try:
        tools_dir = str(Path(__file__).resolve().parents[1])
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from tool_feedback import record_tool_defect

        record_tool_defect(root, tool, symptom, detail, ext=ext, error_kind=error_kind)
    except (ImportError, OSError, ValueError):
        pass


def _is_empty_indexed_file(conn: sqlite3.Connection, repo_root: Path, path: str, lang: str) -> bool:
    if lang == "skip":
        return False
    fpath = repo_root / path
    if not fpath.is_file() or fpath.stat().st_size <= 0:
        return False
    return conn.execute("SELECT COUNT(*) FROM nodes WHERE path = ?", (path,)).fetchone()[0] == 0


def _zero_hit_diagnostics(conn: sqlite3.Connection, scope: ScopeInfo, q_raw: str, q_low: str) -> list[str]:
    q_norm = q_low.replace("_", "").replace("-", "")
    err_paths: list[str] = []
    empty_code: list[tuple[str, str]] = []
    path_hits: list[str] = []
    for path, lang, parse_err in conn.execute("SELECT path, lang, parse_error FROM files ORDER BY path"):
        p_low = path.lower()
        if q_low not in p_low and (not q_norm or q_norm not in p_low.replace("_", "").replace("-", "")):
            continue
        if parse_err:
            err_paths.append(path)
        else:
            path_hits.append(path)
            if _is_empty_indexed_file(conn, scope.repo_root, path, lang):
                empty_code.append((path, lang))
    if err_paths:
        detail = f"0 hits for {q_raw!r} while matching file(s) had parse_error: {', '.join(err_paths[:3])}"
        _log_tool_defect(scope.repo_root, "ae-graph", "missing-symbol", detail, ext=Path(err_paths[0]).suffix.lower(), error_kind="parse_error")
        return [f"WARN: {detail} (logged to hook-incidents.jsonl)"]
    if empty_code:
        ep, elang = empty_code[0]
        detail = f"0 symbols extracted for non-empty {elang} file matching {q_raw!r}: {ep}"
        _log_tool_defect(scope.repo_root, "ae-graph", "missing-symbol", detail, ext=Path(ep).suffix.lower(), error_kind="zero_declarations")
        return [f"WARN: {detail} (logged to hook-incidents.jsonl)"]
    if path_hits:
        return [f"WARN: 0 symbols matched {q_raw!r}, but path(s) exist: {', '.join(path_hits[:3])} (inspect/fix extractor or log via tool_feedback.py)"]
    return []


def cmd_find(args: argparse.Namespace) -> int:
    conn, scope, counts = sync_graph(Path(args.repo), db_path=Path(args.db) if args.db else None)
    q_raw = args.query.strip()
    q_low = q_raw.lower()
    q_toks = set(split_ident_tokens(q_raw).split())
    fts_ids: set[str] = set()
    if fts := _fts_query(q_raw):
        try:
            fts_ids = {r[0] for r in conn.execute("SELECT id FROM nodes_fts WHERE nodes_fts MATCH ?", (fts,))}
        except sqlite3.OperationalError:
            fts_ids = set()

    lang_by_path = dict(conn.execute("SELECT path, lang FROM files"))
    scored: list[tuple[int, str, int, str, str, str]] = []
    for nid, path, s_ln, kind, name, qual, sig, toks in conn.execute(
        "SELECT id, path, start_line, kind, name, qualname, sig, tokens FROM nodes"
    ):
        if (args.kind and kind != args.kind) or (args.lang and lang_by_path.get(path) != args.lang):
            continue
        rank = _match_node_rank(nid, name, qual, path, toks, q_low, q_toks, fts_ids)
        if rank is not None:
            scored.append((rank, path, s_ln, kind, qual, sig))

    scored.extend(_collect_extra_find(conn, q_low, args.kind))
    extra_warns = _zero_hit_diagnostics(conn, scope, q_raw, q_low) if not scored else []
    conn.close()
    scored.sort(key=lambda r: (r[0], r[1], r[2], r[4]))
    limit = max(1, args.limit)
    rows = [f"{p}:{ln}\t{k}\t{q}\t{s}{_owner_suffix(p, scope)}" for _, p, ln, k, q, s in scored[:limit]]
    rows.extend(extra_warns)
    if len(scored) > limit:
        rows.append(f"+{len(scored) - limit} more")
    items = [{"path": p, "line": ln, "kind": k, "name": q, "sig": s, "synced_from": synced_label(p, scope.synced_sources)} for _, p, ln, k, q, s in scored[:limit]]
    return _emit(scope, counts, rows, {"items": items, "total": len(scored)}, args.json)


def _traverse_edges(
    conn: sqlite3.Connection,
    seeds: list[str],
    direction: str,
    max_hops: int,
    max_tier: int,
) -> list[tuple[int, str, str, str, int, int]]:
    visited: set[str] = set(seeds)
    queue: deque[tuple[str, int]] = deque((s, 0) for s in seeds)
    hits: list[tuple[int, str, str, str, int, int]] = []
    while queue:
        cur, hop = queue.popleft()
        if hop >= max_hops:
            continue
        if direction == "in":
            sql = "SELECT src_id, dst_id, kind, tier, callsite_line FROM edges WHERE dst_id = ? AND tier <= ?"
        elif direction == "out":
            sql = "SELECT src_id, dst_id, kind, tier, callsite_line FROM edges WHERE src_id = ? AND tier <= ?"
        else:
            sql = "SELECT src_id, dst_id, kind, tier, callsite_line FROM edges WHERE (src_id = ? OR dst_id = ?) AND tier <= ?"
        params = (cur, cur, max_tier) if direction == "both" else (cur, max_tier)
        for src_id, dst_id, kind, tier, call_ln in conn.execute(sql, params):
            nxt = src_id if direction == "in" else (dst_id if direction == "out" else (dst_id if src_id == cur else src_id))
            hits.append((hop + 1, nxt, kind, src_id, tier, call_ln))
            if nxt not in visited:
                visited.add(nxt)
                queue.append((nxt, hop + 1))
    return hits


def _hit_path(node_id: str, node_meta: dict[str, tuple[str, int, str, str]]) -> str:
    if node_id in node_meta:
        return node_meta[node_id][0]
    if node_id.startswith("file:"):
        return node_id[5:]
    return ""


def _dedupe_hits(
    hits: list[tuple[int, str, str, str, int, int]],
) -> list[tuple[int, str, str, int, list[int]]]:
    grouped: dict[tuple[str, str], tuple[int, int, set[int]]] = {}
    for hop, nxt, kind, _src_id, tier, call_ln in hits:
        key = (nxt, kind)
        cur = grouped.get(key)
        if cur is None:
            grouped[key] = (hop, tier, {call_ln} if call_ln > 0 else set())
            continue
        min_hop, best_tier, lines = cur
        if call_ln > 0:
            lines.add(call_ln)
        grouped[key] = (min(min_hop, hop), min(best_tier, tier), lines)
    out = [(hop, nxt, kind, tier, sorted(lines)) for (nxt, kind), (hop, tier, lines) in grouped.items()]
    out.sort(key=lambda item: (item[0], item[3], item[1], item[2]))
    return out


def _format_callsite_suffix(lines: list[int], decl_line: int) -> str:
    if not lines:
        return ""
    if len(lines) == 1:
        return f"\t@{lines[0]}" if lines[0] != decl_line else ""
    shown = ",".join(str(x) for x in lines[:3])
    ellipsis = "..." if len(lines) > 3 else ""
    return f"\tx{len(lines)}@{shown}{ellipsis}"


def _cmd_graph_walk(args: argparse.Namespace, direction: str) -> int:
    repo_path = resolve_target_repo(Path(args.repo), args.symbol)
    conn, scope, counts = sync_graph(repo_path, db_path=Path(args.db) if args.db else None)
    max_tier = _resolve_min_tier(args.min_tier, EdgeTier.HEURISTIC_REF)
    seeds = _match_seeds(conn, args.symbol, scope)
    node_meta = _load_node_meta(conn)
    deduped = _dedupe_hits(_traverse_edges(conn, seeds, direction, max(1, min(args.depth, 3)), max_tier))
    conn.close()
    rows: list[str] = []
    for h, nxt, k, t, lines in deduped[:40]:
        decl_ln = node_meta[nxt][1] if nxt in node_meta else 1
        rows.append(f"h{h}\t{TIER_NAMES.get(t, 'ast')}\t{k}\t{_node_display(nxt, node_meta)}{_format_callsite_suffix(lines, decl_ln)}")
    if len(deduped) > 40:
        rows.append(f"+{len(deduped) - 40} more")
    items = [
        {"hop": h, "tier": TIER_NAMES.get(t, "ast"), "kind": k, "node": nxt, "count": max(1, len(lines)), "lines": lines[:10]}
        for h, nxt, k, t, lines in deduped[:40]
    ]
    return _emit(scope, counts, rows, {"seeds": seeds, "items": items}, args.json)


def cmd_impact(args: argparse.Namespace) -> int:
    repo_path = resolve_target_repo(Path(args.repo), args.target) if args.diff is None else Path(args.repo)
    conn, scope, counts = sync_graph(repo_path, db_path=Path(args.db) if args.db else None)
    max_tier = int(EdgeTier.HEURISTIC_REF) if args.include_heuristic else _resolve_min_tier(args.min_tier, EdgeTier.FRAMEWORK_GLUE)
    if args.diff is not None:
        seed_files = _diff_paths(scope, args.diff or None)
        seeds = [f"file:{p}" for p in sorted(seed_files)]
        for p in sorted(seed_files):
            seeds.extend(r[0] for r in conn.execute("SELECT id FROM nodes WHERE path = ?", (p,)))
    else:
        seeds = _match_seeds(conn, args.target or "", scope)
    node_meta = _load_node_meta(conn)
    deduped = _dedupe_hits(_traverse_edges(conn, seeds, "in", max(1, min(args.max_hops, 4)), max_tier))
    conn.close()
    tests: set[str] = set()
    for _, nxt, kind, _, _ in deduped:
        hpath = _hit_path(nxt, node_meta)
        if hpath and (kind == "TESTS" or is_test_path(hpath)):
            tests.add(hpath)
    ordered = sorted(deduped, key=lambda item: (is_test_path(_hit_path(item[1], node_meta)), item[0], item[3], item[1], item[2]))
    rows = [f"h{h}\t{TIER_NAMES.get(tier, 'ast')}\t{kind}\t{_node_display(nxt, node_meta)}" for h, nxt, kind, tier, _ in ordered[:30]]
    if len(ordered) > 30:
        rows.append(f"+{len(ordered) - 30} more")
    if tests:
        sorted_tests = sorted(tests)
        suffix = f" (+{len(sorted_tests) - 10} more)" if len(sorted_tests) > 10 else ""
        rows.append("TESTS: " + ", ".join(sorted_tests[:10]) + suffix)
    items = [{"hop": h, "tier": TIER_NAMES.get(t, "ast"), "kind": k, "node": nxt} for h, nxt, k, t, _ in ordered[:30]]
    return _emit(scope, counts, rows, {"seeds": seeds, "items": items, "tests": sorted(tests)}, args.json)


def _live_dirty_changed(root: Path, meta: dict[str, str]) -> bool:
    diff_proc = _git_cmd(root, "diff-files", "--name-only", "-z")
    untr_proc = _git_cmd(root, "ls-files", "-o", "--exclude-standard", "-z")
    dirty_n = len([p for p in diff_proc.stdout.split(b"\0") if p]) if diff_proc.returncode == 0 else 0
    untr_n = len([
        p for p in (b.decode("utf-8", errors="replace") for b in untr_proc.stdout.split(b"\0") if b)
        if not p.startswith((".agent-cache/", ".worktrees/"))
    ]) if untr_proc.returncode == 0 else 0
    return (
        str(dirty_n) != meta.get("dirty_count", "0")
        or str(untr_n) != meta.get("untracked_count", "0")
        or dirty_n > 0
        or untr_n > 0
    )


def _format_turn0_meta(meta: dict[str, str]) -> list[str]:
    out = [meta.get("turn0_repo_map", "REPO_MAP: empty")]
    if active := meta.get("turn0_active_line", ""):
        out.append(active)
    if int(meta.get("parse_error_count", "0") or 0) > 0:
        out.append(f"REPO_MAP_WARN: parse_errors={meta['parse_error_count']} (run doctor)")
    return out[:5]


def read_turn0_repo_map(repo_root: Path, ae_tools: Path) -> list[str]:
    """Return <=5 deterministic lines verifying HEAD and live edits against Turn-0 REPO_MAP."""
    root = repo_root.resolve()
    branch, cur_head = read_head_fast(root)
    if branch == "nogit":
        if _is_multi_repo_parent(root):
            return ["REPO_MAP: multi-repo workspace -> pass --repo <repo>"]
        return [f"REPO_MAP: cold -> run {ae_tools}/ae-graph map --repo ."]
    db_file = root / DEFAULT_DB_REL
    if not db_file.is_file():
        return [f"REPO_MAP: cold -> run {ae_tools}/ae-graph map --repo ."]
    try:
        conn = sqlite3.connect(f"{db_file.as_uri()}?mode=ro", uri=True, timeout=0.02)
        meta = dict(conn.execute("SELECT key, value FROM meta"))
        conn.close()
    except sqlite3.Error:
        return [f"REPO_MAP: cold -> run {ae_tools}/ae-graph map --repo ."]
    cached_root = meta.get("worktree_root", "")
    cached_head = meta.get("head_sha", "")
    tracked_total = int(meta.get("tracked_total", "0") or 0)
    drifted = cached_root != str(root) or cached_head != cur_head
    needs_live = drifted or (tracked_total <= 2500 and _live_dirty_changed(root, meta))
    if needs_live:
        if tracked_total <= 2500:
            try:
                conn, _, _ = sync_graph(root)
                meta = dict(conn.execute("SELECT key, value FROM meta"))
                conn.close()
            except (OSError, sqlite3.Error):
                return [f"REPO_MAP: stale (HEAD {cached_head[:7]} -> {cur_head[:7]}) -> run {ae_tools}/ae-graph map --repo ."]
        elif drifted:
            return [f"REPO_MAP: stale (HEAD {cached_head[:7]} -> {cur_head[:7]}) -> run {ae_tools}/ae-graph map --repo ."]
    return _format_turn0_meta(meta)
