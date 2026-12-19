# Pluggable Code-Graph Interface and Failure-Mode Specification

Review date: 2026-12-19. Scope: domain-neutral reference preserving the failure-mode research, upstream license/supply-chain audit, and unified architecture behind `tools/ae_graph/` (`{ae}/ae-graph`).

## Priority Hierarchy

Design decisions are ordered strictly:

1. **P1 — Correctness & state fidelity (non-negotiable):** Never miss code the agent just wrote, never return symbols from a different branch/worktree/synced copy silently, never drop files on syntax errors or sparse cones, and never report empty search results when a token-equivalent symbol exists.
2. **P2 — Token efficiency:** Minimize repeated discovery turns and context re-billing through a compact Turn-0 spine (`<= 180` tokens) plus terse TSV pull queries (`+N more`).
3. **P3 — Underlying tool speed:** Use shared content-addressed blob caching, single-startup shims, and batched SQLite writes — spending tens of milliseconds on live reconciliation whenever needed to protect P1.

---

## Industry Failure-Mode Catalog (Sources Reviewed 2026-12-19)

| System | Documented Failure Mode / Tradeoff | How Upstream Handled It | Required Invariant in `ae-graph` |
| --- | --- | --- | --- |
| **Claude Code** (Anthropic; Boris Cherny public talks) | Local vector RAG suffered index staleness and silent drift across edits and branch switches. | Removed local vector DB in favor of live agentic `grep`/`glob` over disk (higher discovery token cost). | **Synchronous live-disk reconciliation on every query** — never rely on background file watchers or async embedding lag. |
| **Cursor** (engineering blog on indexing) | Full re-indexes on branch switches; duplicate indexes across linked Git worktrees; fuzzy vector matches over stale docs. | Merkle tree of file/dir hashes anchored to base commit + dirty overlay; diff overlay for worktrees. | **Two-layer store:** immutable `blob_sha` shared cache (`blobs-v2.sqlite`) + strictly isolated per-checkout resolved graph (`code-graph.sqlite`). |
| **Aider** (`Aider-AI/aider` `repomap`) | `mtime`-keyed `diskcache` served stale symbols across branch switches with colliding timestamps; half-written files caused parse failures; oversized maps blew budgets. | Tree-sitter `ERROR`-node recovery; Personalized PageRank seeded on active files with binary-search token packing. | **Content hash (`blake2b`) on every dirty/untracked file** (never `mtime` alone) + **Tree-sitter fallback on `SyntaxError`** + loud `parse_errors` warning + stdlib Personalized PageRank. |
| **`DeusData/codebase-memory-mcp`** | Worktree duplication (`#351`); `.git/info/exclude` & global excludes skipped causing OOM walks (`#489`); FastAPI nested `APIRouter` prefix collisions (`#678`, `#1133`, `#2945`); bus factor ~1–2. | `ignore_worktrees` flag; canonical repo + diff overlay proposals; explicit `index_repository` refreshes. | **Delegate file enumeration to Git** (`ls-files -s -z`, `diff-files -z`, `ls-files -o --exclude-standard -z` with `GIT_OPTIONAL_LOCKS=0 -c core.fsmonitor=false`); fold router prefixes across imports in Phase 2. |
| **`abhigyanpatwari/GitNexus`** | Worktree slug used as project identity, duplicating indexes and mutating tracked docs (`#1259`); index fell behind `HEAD`. | Surfaced `HEAD` drift warning banner; required manual `analyze` rerun. | **Never derive repo identity from a worktree slug or mutate tracked files**; resolve repo root via Git and auto-refresh on `HEAD` drift. |
| **`oraios/serena`** (`solidlsp`) | Cache files embedded primary checkout absolute paths (poisoning worktrees); `--project-from-cwd` pinned stateful MCP sessions to startup directory; runtime LSP auto-downloads. | Manual session restarts per worktree or committed sanitized project YAML. | **Stateless per-query `--repo` resolution** + mandatory line-1 `SCOPE repo=... branch=... head=... root=...` header + zero runtime binary downloads. |
| **Sourcegraph `SCIP` / `Zoekt`** | Batch indexes cover committed default branches only (blind to uncommitted local edits). | Paired with live local editor/agent tools for dirty working-tree code. | **Never make batch SCIP primary.** Use `SCIP` strictly as an opt-in `EXACT_COMPILER` overlay *underneath* the live working-tree graph; store `(start_line, end_line)` from Phase 1. |
| **Windsurf (Cascade) & Augment Code** | Half-written uncommitted edits causing stale signatures; multi-branch contamination. | Live IDE buffer overlay + per-worktree isolation sharing `.git` objects. | Portable CLI equivalent: synchronous `blake2b` hashing + error-tolerant CST salvage of dirty/untracked files on every query. |

---

## Verified License & Supply-Chain Matrix (Reviewed 2026-12-19)

| Candidate / Package | License | Verdict | Notes & Supply-Chain Constraints |
| --- | --- | --- | --- |
| `xberg-io/tree-sitter-language-pack==0.9.1` | MIT | **Keep (pin `<1.0`)** | Offline precompiled ABI3 wheels covering Python, GDScript, JS/TS/TSX, C# (`"csharp"`), SQL, Rust, Go, C/C++, Java, Ruby, Bash, Make. **Hazards:** `>=1.0.0` downloads grammars at runtime; `0.9.1` Windows `ctypes` fallback lacks `restype = c_void_p`; bundled `csharp` grammar raises `ValueError: Incompatible Language version 15. Must be between 13 and 14` against the pinned runtime, so `doctor` runs a 1-call `get_parser(lang)` smoke check and `extractors_poly.py` provides deterministic stdlib regex fallback for C# and polyglot targets until a compatible offline pair is pinned. |
| `tobymao/sqlglot` (bare) | MIT | **Adopt (Phase 2)** | Pure-Python universal wheel (`py3-none-any.whl`) across 30+ SQL dialects (SQLite, DuckDB, Postgres). **Forbid `sqlglot[c]`/`[rs]`** (native mypyc wheels). Gate extraction to DB callsites / anchored SQL; normalize `%s`/`%(name)s`. |
| `Aider-AI/aider` PageRank algorithm | Apache-2.0 | **Adopt math only** | ~80 stdlib Python LOC power iteration over SQLite edges; skip the 50+-dependency `aider-chat` package. |
| `ast-grep/ast-grep` (`sg`) | MIT | **Keep (pinned)** | Stateless structural search/codemod companion; lacks built-in GDScript and removed SQL. |
| `sourcegraph/scip` (`rust-analyzer`) | Apache-2.0 (`MIT OR Apache-2.0`) | **Wrap opt-in (Phase 3)** | ~110-LOC stdlib `scip.proto` reader: handle `gzip` (`\x1f\x8b`), legacy `range=1` plus `SingleLineRange=8`/`MultiLineRange=9`, and enclosing `(start_line, end_line)` caller matching. |
| Headless engine LSPs / `basedpyright` / `typescript-language-server` | MIT / Apache-2.0 | **Wrap opt-in (Phase 3)** | Local or SHA-256-pinned binaries only. Keep `basedpyright` (`nodejs-wheel-binaries`) out of default `pyproject.toml`. TCP engine LSPs (no `--quit`) require bounded `SIGTERM` -> `SIGKILL` teardown. |
| `DeusData/codebase-memory-mcp` | MIT | **Optional fallback** | Static C11 binary + SHA-256/Cosign releases; bus factor ~1–2, heuristic C type propagation, FastAPI prefix collisions, lacks scene/DDL/Make glue. Never load-bearing. |
| `abhigyanpatwari/GitNexus` | `PolyForm-Noncommercial-1.0.0` | **Hard-skip** | Non-commercial source-available license; `npx` + native DB dependency. |
| `oraios/serena` (`serena-agent`) / `solidlsp` / `multilspy` | `GPL-3.0-or-later` (split MIT `solidlsp`) | **Hard-skip** | Copyleft server + `uvx`; `solidlsp`/`multilspy` auto-download unpinned binaries at runtime. |
| `CodeGraphContext` (`kuzudb/kuzu`) | MIT | **Hard-skip** | Default `kuzu` dependency archived Oct 2025; C++/CMake sdist risk; Unix-only Lite alternative. |
| `universal-ctags/ctags` | `GPL-2.0-or-later` | **Hard-skip** | Copyleft, flat definitions only (zero edges), fragmented release binaries. |
| `github/stack-graphs` / `LSIF` | MIT / Apache-2.0 | **Hard-skip** | `stack-graphs` archived Sep 2025; `LSIF` deprecated in favor of `SCIP`. |

---

## Unified Pluggable Architecture

### 1. Single Stable 3-Surface Agent Contract
Swapping backend providers must never alter prompts, host hooks, or CLI/MCP verbs across hosts (Antigravity, Claude Code, Codex, Cursor) or OS targets (Linux, macOS, Windows):

- **Turn-0 Push (`REPO_MAP` inside `repo_card.py`):**
  - Verifies `.git/HEAD` (including linked worktree `gitdir:` + `packed-refs`) in pure Python (`<1ms`, zero subprocesses) against `meta['worktree_root']` and `meta['head_sha']`.
  - Never silently serves an old branch's map after `HEAD` drift: triggers fast incremental sync when warm/small or prints explicit `REPO_MAP: stale (...)`.
  - Deterministic, `<= 180` tokens (`<= 4` lines) spine excluding `env:*`/`make:*` hubs, plus optional 1-line `ACTIVE_EDITS:` summarizing dirty/untracked symbols. Cold repos emit 1 line; non-git multi-repo parent directories emit `REPO_MAP: multi-repo workspace -> pass --repo <repo>`.
  - Adds `0` words to `default_reading` (`configs/guidance-budget.json`).
- **PATH-Free Pull CLI (`{ae}/ae-graph`, `{ae}/ae-graph.cmd`, backwards-compatible `tools/symbol_index.py`):**
  - Single Python startup resolving toolchain `venv` Python from `ready.json` (graceful fallback to system Python 3.12+ stdlib mode). Do **not** hash mutable `ae_graph` source bytes into `toolchain.py:load_lock()` so offline sandboxes stay green during local development.
  - Mandatory line-1 `SCOPE repo=... branch=... head=... root=... indexed=N/M dirty=D untracked=U parse_errors=E` header on every query, plus `[SYNCED_FROM <source>]` ownership tags when lock metadata marks a file as synced/vendored.
  - 10 canonical verbs (terse TSV + `--json`): `map`, `find`, `outline`, `callers`, `callees`, `impact`, `neighbors`, `routes`, `schema`, `doctor` (plus `env`/`targets` compatibility).
- **Optional Thin Stdio MCP Facade (Phase 3):** ~150-LOC stdlib newline-JSON-RPC server (zero `mcp` SDK dependency), off by default to avoid Turn-0 schema bloat.

### 2. Canonical Two-Layer SQLite v2 IR & 4-Tier Edge Model
- **Shared Blob Cache** (`<common-cache>/code-graph/blobs-v2.sqlite`, located via `git rev-parse --git-common-dir` first): keyed by `(blob_sha, provider_id, provider_ver)`. Unmaterialized sparse-worktree tracked files stream from `git cat-file --batch`. Parses run outside DB transactions and commit in `<=200`-blob `BEGIN IMMEDIATE` batches (`WAL`, `busy_timeout=5000`, `DELETE` fallback, non-fatal `SQLITE_BUSY` skip).
- **Per-Checkout Resolved Graph** (`<checkout>/.agent-cache/code-graph.sqlite`, `SCHEMA_VERSION="2"`): strictly isolated per checkout/worktree. Stores `nodes` with **`(start_line, end_line)`**, `nodes_fts` (token-split camelCase/snake_case/path FTS5), `edges`, `env_reads`, `targets`, `pagerank`, and `meta`.
- **Normalized Edge Kinds & 4 Confidence Tiers** (deduplicated/promoted in-place on `(src_id, dst_id, kind, callsite_line)`):
  - Tier 1 `EXACT_COMPILER` (`0.99–1.00`): SCIP/LSP compiler-verified references.
  - Tier 2 `STATIC_AST` (`0.90–0.98`): AST / Tree-sitter / `sqlglot` syntax and literal paths.
  - Tier 3 `FRAMEWORK_GLUE` (`0.85–0.95`): declarative manifests, scene files, router/ORM/lock extractors.
  - Tier 4 `HEURISTIC_REF` (`0.40–0.75`): name-only calls, dynamic dispatch, convention links (**excluded from `impact` by default**; opt-in via `--include-heuristic`).

### 3. Pluggable 4-Slot SPI (`GraphProvider` / `OverlayProvider`)
1. `BuiltinCoreProvider` (default, offline, 5-platform): stdlib `ast` + locked `tree-sitter-language-pack==0.9.1` + stdlib Personalized PageRank.
2. `FrameworkGlueExtractor` plugins: scene/project-root manifests (scoped per nearest ancestor `project.godot`), 2-pass web router prefix folding (`>=2` static URL segments for client glue), callsite-gated pure-Python `sqlglot` lineage, build/test/capability-manifest bridges.
3. `PrecisionOverlayProvider` (opt-in `EXACT_COMPILER`): stdlib `SCIP` ingester + `Content-Length` JSON-RPC headless pinned LSP client.
4. `ExternalGraphProvider` (opt-in, non-load-bearing): SHA-256-pinned `codebase-memory-mcp` adapter + benchmark receipts.

---

## Phased Roadmap & Revision Criteria

- **Phase 1 (MVP — implemented in `tools/ae_graph/`):** Two-layer SQLite v2 (`start_line`/`end_line`, `blake2b` dirty/untracked hashing, `GIT_OPTIONAL_LOCKS=0`, sparse `git cat-file --batch`, `SyntaxError` CST fallback, FTS5 token splitting, `[SYNCED_FROM]` tags), `{ae}/ae-graph` CLI + `.cjs`/`.cs`/`.tsx` blind-spot fixes, minimal `project.godot`/`.tscn` wiring, PageRank `map` + `HEAD`-verified Turn-0 `REPO_MAP`, `find`/`outline`/`callers`/`callees`/`impact`/`neighbors`/`routes`/`schema`/`doctor`.
- **Phase 2:** Lock bare pure-Python `sqlglot` (`py3-none-any.whl`, 7-day cooldown), full 2-hop `.tscn` signal target & `.tres` resource bindings, 2-pass FastAPI prefix folding + `Depends` + React/Next client matching, multi-repo Python read-only federation (bypassing `SQLITE_MAX_ATTACHED=10`).
- **Phase 3:** Stdlib `SCIP` reader, headless pinned LSP overlay, optional `ae-graph mcp` stdio facade, optional `codebase-memory-mcp` adapter, and matched `codex-bench.py` evaluation comparing accepted task rate, discovery tokens, and latency.

**Revision criteria:** Re-evaluate `tree-sitter-language-pack` pin if upstream adds an offline-bundled grammar mode without runtime downloads; re-evaluate external graph engines if a permissive, multi-maintainer tool closes worktree isolation, `.git/info/exclude`, nested scene/DDL glue, and compiler-free offline pinning.
