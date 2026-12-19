"""Edge linker (nested project.godot, Python/JS imports, symbols) and Personalized PageRank."""
from __future__ import annotations

import posixpath
from collections import defaultdict

from .schema import TIER_WEIGHT, EdgeHint, EdgeTier


def build_symbol_maps(conn) -> tuple[set[str], dict[str, str], dict[str, list[str]], dict[str, str], list[str]]:
    """Return (file_paths, pymod_to_file, name_to_nodes, autoload_to_node, godot_roots)."""
    file_paths: set[str] = set()
    pymod_to_file: dict[str, str] = {}
    name_to_nodes: dict[str, list[str]] = defaultdict(list)
    autoload_to_node: dict[str, str] = {}
    godot_roots: list[str] = []

    for (rel,) in conn.execute("SELECT path FROM files WHERE lang != 'skip'"):
        file_paths.add(rel)
        if rel.endswith(".py"):
            mod = rel[:-3].replace("/", ".")
            pymod_to_file[mod] = rel
            if mod.endswith(".__init__"):
                pymod_to_file[mod[:-9]] = rel
        if rel == "project.godot" or rel.endswith("/project.godot"):
            godot_roots.append(posixpath.dirname(rel))
    godot_roots.sort(key=len, reverse=True)

    for nid, qual, name in conn.execute("SELECT id, qualname, name FROM nodes"):
        name_to_nodes[name].append(nid)
        if qual.startswith("autoload:"):
            autoload_to_node[name] = nid
    return file_paths, pymod_to_file, name_to_nodes, autoload_to_node, godot_roots


def nearest_godot_root(relpath: str, godot_roots: list[str]) -> str:
    for root in godot_roots:
        if not root or relpath == root or relpath.startswith(root + "/"):
            return root
    return ""


def _resolve_res(src_path: str, res_uri: str, file_paths: set[str], godot_roots: list[str]) -> str:
    sub = res_uri.removeprefix("res://").lstrip("/")
    root = nearest_godot_root(src_path, godot_roots)
    cand = posixpath.normpath(f"{root}/{sub}" if root else sub)
    if cand in file_paths:
        return f"file:{cand}"
    return f"godot:{root}::{res_uri}"


def _resolve_pymod(src_path: str, mod_spec: str, pymod_to_file: dict[str, str]) -> str | None:
    if mod_spec.startswith("."):
        dots = len(mod_spec) - len(mod_spec.lstrip("."))
        tail = mod_spec[dots:]
        base_dir = posixpath.dirname(src_path)
        for _ in range(max(0, dots - 1)):
            base_dir = posixpath.dirname(base_dir)
        joined = posixpath.normpath(f"{base_dir}/{tail.replace('.', '/')}" if tail else base_dir)
        key = joined.replace("/", ".").strip(".")
        if key in pymod_to_file:
            return f"file:{pymod_to_file[key]}"
        return None
    if mod_spec in pymod_to_file:
        return f"file:{pymod_to_file[mod_spec]}"
    parts = mod_spec.split(".")
    for idx in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:idx])
        if prefix in pymod_to_file:
            return f"file:{pymod_to_file[prefix]}"
    return None


def _resolve_jsmod(src_path: str, spec: str, file_paths: set[str]) -> str | None:
    if not spec.startswith("."):
        return None
    base = posixpath.normpath(posixpath.join(posixpath.dirname(src_path), spec))
    for ext in ("", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".jsx", "/index.js", "/index.ts", "/index.tsx"):
        cand = base + ext
        if cand in file_paths:
            return f"file:{cand}"
    return None


def _resolve_dst(
    src_path: str,
    hint: EdgeHint,
    file_paths: set[str],
    pymod_to_file: dict[str, str],
    name_to_nodes: dict[str, list[str]],
    godot_roots: list[str],
) -> tuple[str | None, int, float]:
    dst = hint.dst_hint
    if dst.startswith("res:"):
        return _resolve_res(src_path, dst[4:], file_paths, godot_roots), hint.tier, hint.confidence
    if dst.startswith("pymod:"):
        resolved = _resolve_pymod(src_path, dst[6:], pymod_to_file)
        return (resolved, hint.tier, hint.confidence) if resolved else (None, hint.tier, hint.confidence)
    if dst.startswith("jsmod:"):
        resolved = _resolve_jsmod(src_path, dst[6:], file_paths)
        return (resolved, hint.tier, hint.confidence) if resolved else (None, hint.tier, hint.confidence)
    if dst.startswith(("env:", "route:", "sql:", "autoload:")):
        return dst, hint.tier, hint.confidence
    if dst.startswith("sym:"):
        sym_name = dst[4:]
        cands = name_to_nodes.get(sym_name, [])
        if not cands:
            return None, hint.tier, hint.confidence
        if len(cands) == 1:
            return cands[0], hint.tier, hint.confidence
        same_root = [c for c in cands if c.startswith(f"node:{src_path}::")]
        if len(same_root) == 1:
            return same_root[0], hint.tier, hint.confidence
        return cands[0], max(hint.tier, EdgeTier.HEURISTIC_REF), min(hint.confidence, 0.50)
    return dst, hint.tier, hint.confidence


def _resolve_src(src_path: str, src_qual: str) -> str:
    if src_qual.startswith(("file:", "autoload:", "sql:")):
        return src_qual
    return f"node:{src_path}::{src_qual}"


def _upsert_edge(conn, row: tuple[str, str, str, int, float, str, int, str]) -> None:
    conn.execute(
        """
        INSERT INTO edges (src_id, dst_id, kind, tier, confidence, provider, callsite_line, detail)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(src_id, dst_id, kind, callsite_line) DO UPDATE SET
            tier = CASE WHEN excluded.tier < edges.tier THEN excluded.tier ELSE edges.tier END,
            confidence = CASE WHEN excluded.tier < edges.tier OR (excluded.tier = edges.tier AND excluded.confidence > edges.confidence)
                         THEN excluded.confidence ELSE edges.confidence END,
            provider = CASE WHEN excluded.tier < edges.tier OR (excluded.tier = edges.tier AND excluded.confidence > edges.confidence)
                       THEN excluded.provider ELSE edges.provider END,
            detail = CASE WHEN excluded.detail != '' THEN excluded.detail ELSE edges.detail END
        """,
        row,
    )


def link_all_edges(conn, raw_hints: dict[str, list[EdgeHint]]) -> int:
    """Resolve raw EdgeHints into canonical deduplicated edges with tier promotion."""
    file_paths, pymod_to_file, name_to_nodes, _, godot_roots = build_symbol_maps(conn)
    conn.execute("DELETE FROM edges")
    count = 0
    for src_path, hints in raw_hints.items():
        for hint in hints:
            src_id = _resolve_src(src_path, hint.src_qual)
            dst_id, tier, conf = _resolve_dst(src_path, hint, file_paths, pymod_to_file, name_to_nodes, godot_roots)
            if not dst_id or dst_id == src_id:
                continue
            _upsert_edge(conn, (src_id, dst_id, hint.kind, int(tier), float(conf), hint.provider, hint.callsite_line, hint.detail))
            count += 1
    return count


def _build_file_adj(conn, file_set: set[str]) -> tuple[dict[str, dict[str, float]], set[str]]:
    adj: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    entrypoints: set[str] = set()
    for src_id, dst_id, kind, tier in conn.execute("SELECT src_id, dst_id, kind, tier FROM edges"):
        if dst_id.startswith(("env:", "make:")):
            continue
        sf, df = _edge_id_to_file(src_id), _edge_id_to_file(dst_id)
        if sf in file_set and df in file_set and sf != df:
            adj[sf][df] += TIER_WEIGHT.get(tier, 0.15)
        if kind in ("DECLARES_ENTRY", "REGISTERS_AUTOLOAD") and df in file_set:
            entrypoints.add(df)
        elif kind == "EXPOSES_ROUTE" and sf in file_set:
            entrypoints.add(sf)
    return adj, entrypoints


def _pagerank_step(
    files: list[str],
    ranks: dict[str, float],
    adj: dict[str, dict[str, float]],
    seeds: set[str],
    damping: float,
    prior_boost: float,
) -> dict[str, float]:
    n = len(files)
    base = (1.0 - damping) / n
    seed_mass = (1.0 - damping) * prior_boost / len(seeds) if prior_boost else 0.0
    nxt = {f: base * (1.0 - prior_boost) + (seed_mass if f in seeds else 0.0) for f in files}
    dangling = 0.0
    for sf in files:
        outs = adj.get(sf)
        if not outs:
            dangling += ranks[sf]
            continue
        share = damping * ranks[sf] / sum(outs.values())
        for df, w in outs.items():
            nxt[df] += share * w
    if dangling:
        add = damping * dangling / n
        for f in files:
            nxt[f] += add
    return nxt


def compute_pagerank(
    conn,
    focus_files: set[str] | None = None,
    damping: float = 0.85,
    iters: int = 20,
) -> dict[str, float]:
    """Pure-stdlib Personalized PageRank over file-level graph (excluding env/make hubs)."""
    files = [r[0] for r in conn.execute("SELECT path FROM files WHERE lang != 'skip' ORDER BY path")]
    if not files:
        return {}
    file_set = set(files)
    adj, entrypoints = _build_file_adj(conn, file_set)
    seeds = ({f for f in focus_files if f in file_set} or file_set) if focus_files else (entrypoints or file_set)
    prior_boost = 0.70 if focus_files else (0.25 if entrypoints else 0.0)
    ranks = {f: 1.0 / len(files) for f in files}
    for _ in range(iters):
        ranks = _pagerank_step(files, ranks, adj, seeds, damping, prior_boost)
    return ranks


def _edge_id_to_file(node_id: str) -> str:
    if node_id.startswith("file:"):
        return node_id[5:]
    if node_id.startswith("node:") and "::" in node_id:
        return node_id[5:].split("::", 1)[0]
    return ""


_VENDOR_SEGMENTS = ("/vendor/", "/third_party/", "/dist/", "/build/")
_MINIFIED_SUFFIXES = (".min.js", ".min.mjs", ".min.cjs", ".bundle.js")


def _is_vendor_or_minified(path: str) -> bool:
    padded = f"/{path}"
    return any(seg in padded for seg in _VENDOR_SEGMENTS) or path.endswith(_MINIFIED_SUFFIXES)


def build_turn0_summary(conn, ranks: dict[str, float], dirty_paths: set[str], max_chars: int = 620) -> tuple[str, str]:
    """Build deterministic <=180-token REPO_MAP spine + optional ACTIVE_EDITS line."""
    top_symbols: dict[str, list[str]] = defaultdict(list)
    for path, _kind, name in conn.execute(
        "SELECT path, kind, name FROM nodes "
        "WHERE kind IN ('class', 'func', 'table', 'view') "
        "ORDER BY path, CASE kind WHEN 'class' THEN 0 WHEN 'table' THEN 1 WHEN 'view' THEN 2 ELSE 3 END, start_line"
    ):
        if len(top_symbols[path]) < 3 and name not in top_symbols[path]:
            top_symbols[path].append(name)

    ordered = sorted(ranks.items(), key=lambda item: (-item[1], item[0]))
    hubs: list[str] = []
    used = 0
    for path, _score in ordered:
        if _is_vendor_or_minified(path):
            continue
        syms = ",".join(top_symbols.get(path, [])[:2])
        tok = f"{path}({syms})" if syms else path
        if len(hubs) >= 8 or (hubs and used + len(tok) + 3 > max_chars):
            break
        hubs.append(tok)
        used += len(tok) + 3

    repo_map = "REPO_MAP: " + " | ".join(hubs) if hubs else "REPO_MAP: empty"

    active_items: list[str] = []
    for path in sorted(dirty_paths):
        syms = ",".join(top_symbols.get(path, [])[:2])
        active_items.append(f"{path}({syms})" if syms else path)
        if len(active_items) >= 5:
            break
    active_line = f"ACTIVE_EDITS: {' | '.join(active_items)}" if active_items else ""
    return repo_map, active_line
