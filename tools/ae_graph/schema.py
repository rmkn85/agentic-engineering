"""Canonical graph IR dataclasses, 4-tier edge taxonomy, and pluggable provider SPI."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Protocol, runtime_checkable

SCHEMA_VERSION = "2"

EDGE_KINDS = frozenset({
    "IMPORTS",
    "INHERITS",
    "IMPLEMENTS",
    "OVERRIDES",
    "DEFINES",
    "CALLS",
    "REFERENCES",
    "ATTACHES_SCRIPT",
    "INSTANTIATES_SCENE",
    "CONNECTS_SIGNAL",
    "REGISTERS_AUTOLOAD",
    "EXPOSES_ROUTE",
    "FETCHES_ROUTE",
    "QUERIES_TABLE",
    "FOREIGN_KEY",
    "READS_ENV",
    "EXPORTS_ENV",
    "DECLARES_ENTRY",
    "TESTS",
    "SYNCED_FROM_PACK",
})


class EdgeTier(IntEnum):
    EXACT_COMPILER = 1
    STATIC_AST = 2
    FRAMEWORK_GLUE = 3
    HEURISTIC_REF = 4


TIER_NAMES: dict[int, str] = {
    EdgeTier.EXACT_COMPILER: "exact",
    EdgeTier.STATIC_AST: "ast",
    EdgeTier.FRAMEWORK_GLUE: "glue",
    EdgeTier.HEURISTIC_REF: "heuristic",
}
NAME_TO_TIER: dict[str, EdgeTier] = {v: EdgeTier(k) for k, v in TIER_NAMES.items()}
TIER_WEIGHT: dict[int, float] = {
    EdgeTier.EXACT_COMPILER: 1.0,
    EdgeTier.STATIC_AST: 1.0,
    EdgeTier.FRAMEWORK_GLUE: 1.0,
    EdgeTier.HEURISTIC_REF: 0.15,
}


@dataclass(frozen=True)
class ScopeInfo:
    repo_root: Path
    repo_name: str
    is_git: bool
    git_dir: Path | None
    git_common_dir: Path | None
    branch: str
    head_sha: str
    is_worktree: bool
    worktree_count: int
    is_multi_repo_parent: bool
    synced_sources: dict[str, str] = field(default_factory=dict)

    @property
    def short_head(self) -> str:
        return self.head_sha[:7] if self.head_sha and self.head_sha != "-" else "-"


@dataclass(frozen=True)
class NodeRec:
    kind: str
    name: str
    qualname: str
    sig: str
    start_line: int
    end_line: int


@dataclass(frozen=True)
class EdgeHint:
    src_qual: str
    dst_hint: str
    kind: str
    tier: int
    confidence: float
    provider: str
    callsite_line: int
    detail: str = ""


@dataclass(frozen=True)
class EnvRec:
    line: int
    env_name: str
    expr: str


@dataclass(frozen=True)
class TargetRec:
    line: int
    target: str
    sig: str


@dataclass
class FileExtraction:
    lang: str
    nodes: list[NodeRec] = field(default_factory=list)
    edges: list[EdgeHint] = field(default_factory=list)
    envs: list[EnvRec] = field(default_factory=list)
    targets: list[TargetRec] = field(default_factory=list)
    parse_error: bool = False

    def to_dict(self) -> dict:
        return {
            "lang": self.lang,
            "parse_error": self.parse_error,
            "nodes": [
                [n.kind, n.name, n.qualname, n.sig, n.start_line, n.end_line]
                for n in self.nodes
            ],
            "edges": [
                [e.src_qual, e.dst_hint, e.kind, e.tier, e.confidence, e.provider, e.callsite_line, e.detail]
                for e in self.edges
            ],
            "envs": [[e.line, e.env_name, e.expr] for e in self.envs],
            "targets": [[t.line, t.target, t.sig] for t in self.targets],
        }

    @classmethod
    def from_dict(cls, data: dict) -> FileExtraction:
        return cls(
            lang=str(data["lang"]),
            parse_error=bool(data.get("parse_error", False)),
            nodes=[NodeRec(*row) for row in data.get("nodes", [])],
            edges=[EdgeHint(*row) for row in data.get("edges", [])],
            envs=[EnvRec(*row) for row in data.get("envs", [])],
            targets=[TargetRec(*row) for row in data.get("targets", [])],
        )


@runtime_checkable
class GraphProvider(Protocol):
    provider_id: str
    version: str

    def supports(self, relpath: str, head_bytes: bytes = b"") -> str | None: ...

    def extract_file(self, relpath: str, data: bytes, lang: str) -> FileExtraction: ...


@runtime_checkable
class OverlayProvider(Protocol):
    provider_id: str
    version: str

    def apply_overlay(self, conn, scope: ScopeInfo) -> int: ...


_CAMEL_BOUNDARY = re.compile(r"([a-z0-9])([A-Z])|([A-Z]+)([A-Z][a-z])")
_TOKEN_SPLIT = re.compile(r"[^A-Za-z0-9]+")


def split_ident_tokens(text: str) -> str:
    """Split camelCase, PascalCase, snake_case, and path tokens for anti-duplicate search."""
    expanded = _CAMEL_BOUNDARY.sub(lambda m: f"{m.group(1) or m.group(3)} {m.group(2) or m.group(4)}", text)
    parts = [tok.lower() for tok in _TOKEN_SPLIT.split(expanded) if tok]
    seen: list[str] = []
    for tok in parts:
        if tok not in seen:
            seen.append(tok)
    return " ".join(seen)


def compact_text(text: str, limit: int = 120) -> str:
    collapsed = " ".join(text.strip().split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 3] + "..."


CHECKOUT_DDL = """
DROP TABLE IF EXISTS meta;
DROP TABLE IF EXISTS files;
DROP TABLE IF EXISTS nodes;
DROP TABLE IF EXISTS nodes_fts;
DROP TABLE IF EXISTS edges;
DROP TABLE IF EXISTS env_reads;
DROP TABLE IF EXISTS targets;
DROP TABLE IF EXISTS pagerank;
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE files (
    path TEXT PRIMARY KEY,
    blob_sha TEXT NOT NULL,
    dirty INTEGER NOT NULL,
    untracked INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    lang TEXT NOT NULL,
    parse_error INTEGER NOT NULL,
    virtual_blob INTEGER NOT NULL,
    raw_edges TEXT NOT NULL
);
CREATE TABLE nodes (
    id TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    qualname TEXT NOT NULL,
    sig TEXT NOT NULL,
    tokens TEXT NOT NULL
);
CREATE VIRTUAL TABLE nodes_fts USING fts5(
    id UNINDEXED,
    name,
    qualname,
    path,
    tokens
);
CREATE TABLE edges (
    src_id TEXT NOT NULL,
    dst_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    tier INTEGER NOT NULL,
    confidence REAL NOT NULL,
    provider TEXT NOT NULL,
    callsite_line INTEGER NOT NULL,
    detail TEXT NOT NULL,
    PRIMARY KEY (src_id, dst_id, kind, callsite_line)
);
CREATE TABLE env_reads (
    path TEXT NOT NULL,
    line INTEGER NOT NULL,
    env_name TEXT NOT NULL,
    expr TEXT NOT NULL
);
CREATE TABLE targets (
    path TEXT NOT NULL,
    line INTEGER NOT NULL,
    target TEXT NOT NULL,
    sig TEXT NOT NULL
);
CREATE TABLE pagerank (
    path TEXT PRIMARY KEY,
    score REAL NOT NULL
);
CREATE INDEX idx_nodes_path ON nodes(path);
CREATE INDEX idx_nodes_name ON nodes(name);
CREATE INDEX idx_edges_src ON edges(src_id);
CREATE INDEX idx_edges_dst ON edges(dst_id);
CREATE INDEX idx_edges_kind ON edges(kind);
CREATE INDEX idx_env_name ON env_reads(env_name);
CREATE INDEX idx_targets_name ON targets(target);
"""
