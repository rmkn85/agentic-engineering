"""Two-layer SQLite v2 store: shared content-addressed blob cache + per-checkout resolved graph."""
from __future__ import annotations

import errno
import json
import sqlite3
import tempfile
import time
import urllib.parse
from pathlib import Path

from .extractors import BuiltinCoreProvider
from .git_state import BatchBlobReader, enumerate_files, resolve_scope
from .linker import build_turn0_summary, compute_pagerank, link_all_edges
from .schema import (
    CHECKOUT_DDL,
    SCHEMA_VERSION,
    EdgeHint,
    FileExtraction,
    GraphProvider,
    OverlayProvider,
    ScopeInfo,
    split_ident_tokens,
)

BLOB_SCHEMA = "2"
DEFAULT_DB_REL = ".agent-cache/code-graph.sqlite"
DEFAULT_BLOB_REL = "code-graph/blobs-v2.sqlite"


def _common_cache_root(scope: ScopeInfo) -> Path:
    if scope.git_common_dir is not None:
        parent = scope.git_common_dir.parent
        if parent.name == ".git" or (parent / ".agent-cache").is_dir():
            return parent / ".agent-cache"
        if (parent.parent / "tools" / "make").is_file() and (parent.parent / ".agent-cache").is_dir():
            return parent.parent / ".agent-cache"
        return parent / ".agent-cache"
    return scope.repo_root / ".agent-cache"


def _open_blob_cache(path: Path) -> sqlite3.Connection | None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS blobs (
                blob_sha TEXT NOT NULL,
                provider_id TEXT NOT NULL,
                provider_ver TEXT NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (blob_sha, provider_id, provider_ver)
            )
            """
        )
        return conn
    except (OSError, sqlite3.OperationalError):
        return None


def _init_checkout_db(conn: sqlite3.Connection) -> None:
    cur_ver = None
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        cur_ver = row[0] if row else None
    except sqlite3.OperationalError:
        cur_ver = None
    if cur_ver == SCHEMA_VERSION:
        return
    conn.executescript(CHECKOUT_DDL)
    conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))


def _flush_blob_batch(blob_conn: sqlite3.Connection | None, batch: list[tuple[str, str, str, str]]) -> None:
    if blob_conn is None or not batch:
        return
    try:
        blob_conn.execute("BEGIN IMMEDIATE")
        blob_conn.executemany(
            "INSERT OR REPLACE INTO blobs(blob_sha, provider_id, provider_ver, payload) VALUES (?, ?, ?, ?)",
            batch,
        )
        blob_conn.execute("COMMIT")
    except sqlite3.OperationalError:
        try:
            blob_conn.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass


def _lookup_blob(blob_conn: sqlite3.Connection | None, sha: str, prov: GraphProvider) -> FileExtraction | None:
    if blob_conn is None or not sha:
        return None
    try:
        row = blob_conn.execute(
            "SELECT payload FROM blobs WHERE blob_sha = ? AND provider_id = ? AND provider_ver = ?",
            (sha, prov.provider_id, prov.version),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    try:
        return FileExtraction.from_dict(json.loads(row[0]))
    except (ValueError, KeyError, TypeError):
        return None


def _store_file_extraction(conn: sqlite3.Connection, rel: str, rec: dict, ext: FileExtraction, virtual_blob: int) -> None:
    for tbl in ("nodes", "nodes_fts", "env_reads", "targets"):
        conn.execute(f"DELETE FROM {tbl} WHERE path = ?", (rel,))
    raw_edges = json.dumps(ext.to_dict()["edges"])
    conn.execute(
        """
        INSERT OR REPLACE INTO files(path, blob_sha, dirty, untracked, content_hash, lang, parse_error, virtual_blob, raw_edges)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (rel, rec["blob_sha"], rec["dirty"], rec["untracked"], rec["content_hash"], ext.lang, int(ext.parse_error), virtual_blob, raw_edges),
    )
    if ext.lang == "skip":
        return
    node_rows = []
    fts_rows = []
    for n in ext.nodes:
        nid = f"node:{rel}::{n.qualname}"
        toks = split_ident_tokens(f"{rel} {n.qualname} {n.name}")
        node_rows.append((nid, rel, n.start_line, n.end_line, n.kind, n.name, n.qualname, n.sig, toks))
        fts_rows.append((nid, n.name, n.qualname, rel, toks))
    conn.executemany(
        "INSERT OR REPLACE INTO nodes(id, path, start_line, end_line, kind, name, qualname, sig, tokens) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        node_rows,
    )
    conn.executemany("INSERT INTO nodes_fts(id, name, qualname, path, tokens) VALUES (?, ?, ?, ?, ?)", fts_rows)
    conn.executemany(
        "INSERT INTO env_reads(path, line, env_name, expr) VALUES (?, ?, ?, ?)",
        [(rel, e.line, e.env_name, e.expr) for e in ext.envs],
    )
    conn.executemany(
        "INSERT INTO targets(path, line, target, sig) VALUES (?, ?, ?, ?)",
        [(rel, t.line, t.target, t.sig) for t in ext.targets],
    )


def _load_file_bytes(scope: ScopeInfo, rel: str, rec: dict, blob_reader: BatchBlobReader) -> tuple[bytes | None, int]:
    fpath = scope.repo_root / rel
    if fpath.is_file() and not fpath.is_symlink():
        try:
            return fpath.read_bytes(), 0
        except OSError:
            return None, 0
    if rec["dirty"] == 0 and rec["blob_sha"]:
        return blob_reader.read_blob(rec["blob_sha"]), 1
    return None, 0


def _file_is_fresh(existing: dict[str, tuple], rel: str, rec: dict) -> bool:
    prev = existing.get(rel)
    if prev is None:
        return False
    p_blob, p_dirty, p_untr, p_hash = prev
    if rec["dirty"] == 0 and p_dirty == 0 and rec["untracked"] == 0 and p_untr == 0:
        return bool(rec["blob_sha"]) and rec["blob_sha"] == p_blob
    return bool(rec["content_hash"]) and rec["content_hash"] == p_hash and p_dirty == rec["dirty"] and p_untr == rec["untracked"]


def _sync_single_file(
    scope: ScopeInfo,
    rel: str,
    rec: dict,
    prov: GraphProvider,
    blob_conn: sqlite3.Connection | None,
    blob_reader: BatchBlobReader,
) -> tuple[FileExtraction, int, tuple[str, str, str, str] | None]:
    if rec["dirty"] == 0 and rec["blob_sha"]:
        cached = _lookup_blob(blob_conn, rec["blob_sha"], prov)
        if cached is not None:
            on_disk = (scope.repo_root / rel).is_file()
            return cached, 0 if on_disk else 1, None
    data, virtual = _load_file_bytes(scope, rel, rec, blob_reader)
    if data is None:
        return FileExtraction(lang="skip"), virtual, None
    lang = prov.supports(rel, data[:96])
    if lang is None:
        ext = FileExtraction(lang="skip")
    else:
        ext = prov.extract_file(rel, data, lang)
    blob_entry = None
    if rec["dirty"] == 0 and rec["blob_sha"]:
        blob_entry = (rec["blob_sha"], prov.provider_id, prov.version, json.dumps(ext.to_dict()))
    return ext, virtual, blob_entry


def _write_metadata(conn: sqlite3.Connection, scope: ScopeInfo, ranks: dict[str, float], dirty_set: set[str], counts: dict[str, int], prov: GraphProvider) -> None:
    repo_map, active_line = build_turn0_summary(conn, ranks, dirty_set)
    meta_rows = [
        ("worktree_root", str(scope.repo_root)),
        ("branch", scope.branch),
        ("head_sha", scope.head_sha),
        ("provider_sig", f"{prov.provider_id}:{prov.version}"),
        ("dirty_count", str(counts["dirty"])),
        ("untracked_count", str(counts["untracked"])),
        ("parse_error_count", str(counts["parse_errors"])),
        ("virtual_blob_count", str(counts["virtual_blobs"])),
        ("indexed_files", str(counts["indexed_files"])),
        ("tracked_total", str(counts["tracked_total"])),
        ("turn0_repo_map", repo_map),
        ("turn0_active_line", active_line),
    ]
    conn.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", meta_rows)


def _collect_updates(
    scope: ScopeInfo,
    entries: dict[str, dict],
    existing: dict[str, tuple],
    prov: GraphProvider,
) -> tuple[list[tuple[str, dict, FileExtraction, int]], int]:
    blob_conn = _open_blob_cache(_common_cache_root(scope) / DEFAULT_BLOB_REL)
    blob_batch: list[tuple[str, str, str, str]] = []
    parsed_updates: list[tuple[str, dict, FileExtraction, int]] = []
    cached = 0
    with BatchBlobReader(scope.repo_root) as blob_reader:
        for rel, rec in entries.items():
            if _file_is_fresh(existing, rel, rec):
                cached += 1
                continue
            ext, virtual, blob_entry = _sync_single_file(scope, rel, rec, prov, blob_conn, blob_reader)
            parsed_updates.append((rel, rec, ext, virtual))
            if blob_entry is not None:
                blob_batch.append(blob_entry)
                if len(blob_batch) >= 200:
                    _flush_blob_batch(blob_conn, blob_batch)
                    blob_batch.clear()
    _flush_blob_batch(blob_conn, blob_batch)
    if blob_conn is not None:
        blob_conn.close()
    return parsed_updates, cached


def _relink_and_rank(
    conn: sqlite3.Connection,
    scope: ScopeInfo,
    changed_graph: bool,
    overlays: list[OverlayProvider] | None,
) -> tuple[int, dict[str, float]]:
    if not changed_graph and conn.execute("SELECT COUNT(*) FROM pagerank").fetchone()[0] > 0:
        return conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0], dict(conn.execute("SELECT path, score FROM pagerank"))
    raw_hints = {
        rel: [EdgeHint(*e) for e in json.loads(raw_json)]
        for rel, raw_json in conn.execute("SELECT path, raw_edges FROM files WHERE lang != 'skip'")
    }
    link_all_edges(conn, raw_hints)
    for ov in overlays or []:
        ov.apply_overlay(conn, scope)
    edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
    ranks = compute_pagerank(conn)
    conn.execute("DELETE FROM pagerank")
    conn.executemany("INSERT INTO pagerank(path, score) VALUES (?, ?)", ranks.items())
    return edge_count, ranks


def _is_readonly_error(exc: BaseException) -> bool:
    if isinstance(exc, OSError):
        return exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM)
    if isinstance(exc, sqlite3.OperationalError):
        msg = str(exc).lower()
        return "readonly" in msg or "read-only" in msg or "unable to open database file" in msg
    return False


def _open_readonly_existing(target_db: Path, scope: ScopeInfo, t0: float) -> tuple[sqlite3.Connection, ScopeInfo, dict[str, int]]:
    uri = f"file:{urllib.parse.quote(str(target_db))}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    def _meta_int(key: str) -> int:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return int(row[0]) if row and str(row[0]).isdigit() else 0
    counts = {
        "tracked_total": _meta_int("tracked_total"),
        "indexed_files": _meta_int("indexed_files"),
        "updated": 0,
        "cached": _meta_int("indexed_files"),
        "edges": conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
        "dirty": _meta_int("dirty_count"),
        "untracked": _meta_int("untracked_count"),
        "parse_errors": _meta_int("parse_error_count"),
        "virtual_blobs": _meta_int("virtual_blob_count"),
        "ms": round((time.monotonic() - t0) * 1000),
        "readonly": 1,
    }
    return conn, scope, counts


def _open_writable_checkout_db(target_db: Path) -> sqlite3.Connection:
    target_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target_db), timeout=5.0)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        conn.execute("PRAGMA journal_mode=DELETE")
    _init_checkout_db(conn)
    return conn


def sync_graph(
    repo_arg: Path,
    *,
    db_path: Path | None = None,
    provider: GraphProvider | None = None,
    overlays: list[OverlayProvider] | None = None,
) -> tuple[sqlite3.Connection, ScopeInfo, dict[str, int]]:
    """Synchronously reconcile live disk + git state into the per-checkout SQLite v2 graph."""
    t0 = time.monotonic()
    prov = provider or BuiltinCoreProvider()
    scope = resolve_scope(repo_arg)
    target_db = db_path.resolve() if db_path is not None else (scope.repo_root / DEFAULT_DB_REL).resolve()
    try:
        conn = _open_writable_checkout_db(target_db)
    except (OSError, sqlite3.OperationalError) as exc:
        if not _is_readonly_error(exc):
            raise
        if target_db.is_file():
            return _open_readonly_existing(target_db, scope, t0)
        fallback_db = Path(tempfile.gettempdir()) / "ae-graph" / f"{scope.repo_root.name}.sqlite"
        conn = _open_writable_checkout_db(fallback_db)

    entries, dirty_count, untr_count = enumerate_files(scope)
    cur_sig = f"{prov.provider_id}:{prov.version}"
    prev_sig_row = conn.execute("SELECT value FROM meta WHERE key = 'provider_sig'").fetchone()
    existing = (
        {}
        if (prev_sig_row is None or prev_sig_row[0] != cur_sig)
        else {
            row[0]: (row[1], row[2], row[3], row[4])
            for row in conn.execute("SELECT path, blob_sha, dirty, untracked, content_hash FROM files")
        }
    )
    parsed_updates, cached = _collect_updates(scope, entries, existing, prov)
    removed = set(existing) - set(entries)
    with conn:
        if prev_sig_row is None or prev_sig_row[0] != cur_sig:
            for tbl in ("nodes_fts", "nodes", "env_reads", "targets", "files"):
                conn.execute(f"DELETE FROM {tbl}")
        for stale in removed:
            for tbl in ("nodes_fts", "nodes", "env_reads", "targets", "files"):
                conn.execute(f"DELETE FROM {tbl} WHERE path = ?", (stale,))
        for rel, rec, ext, virtual in parsed_updates:
            _store_file_extraction(conn, rel, rec, ext, virtual)
        edge_count, ranks = _relink_and_rank(conn, scope, bool(removed or parsed_updates or overlays), overlays)
        counts = {
            "tracked_total": len(entries),
            "indexed_files": conn.execute("SELECT COUNT(*) FROM files WHERE lang != 'skip'").fetchone()[0],
            "updated": len(parsed_updates) + len(removed),
            "cached": cached,
            "edges": edge_count,
            "dirty": dirty_count,
            "untracked": untr_count,
            "parse_errors": conn.execute("SELECT COUNT(*) FROM files WHERE parse_error = 1").fetchone()[0],
            "virtual_blobs": conn.execute("SELECT COUNT(*) FROM files WHERE virtual_blob = 1").fetchone()[0],
            "ms": round((time.monotonic() - t0) * 1000),
        }
        _write_metadata(conn, scope, ranks, {rel for rel, rec in entries.items() if rec["dirty"] == 1}, counts, prov)
    return conn, scope, counts
