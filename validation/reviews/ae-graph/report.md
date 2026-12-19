# Phase B Independent Blind Re-Verification Report (`c21d884`..`836b32a`)

**Verdict:** `accepted` (all `F1`–`F3` findings and all 3 non-blocking cleanups verified resolved; `C1`–`C16`, `D1`, `D2` pass; 0 tracked modifications made during review).

## Checks Executed

All shell commands ran read-only wrapped in `quiet-run --` (or `--timeout 400 --` for `make prove`). No tracked files were edited and all ad-hoc probes used `tempfile.TemporaryDirectory`.

- **Frame integrity:** `python3 tools/blind_review.py validate-frame --request validation/reviews/ae-graph/request.md --failure-evidence validation/reviews/ae-graph/evidence.md --framing validation/reviews/ae-graph/frame.json` -> **PASS** (`framing complete; discrepancies have hash-bound artifact evidence`).
- **Lint:** `ruff check --select E9,F,C901,PLR0912 tools/ae_graph tools/ae_graph.py tools/repo_card.py tools/efficiency_guard.py tools/tests/test_ae_graph.py tools/tests/test_symbol_index.py` -> **PASS** (`All checks passed!`).
- **System Python tests:** `python3 -m unittest -v tools.tests.test_ae_graph tools.tests.test_symbol_index tools.tests.test_repo_card tools.tests.test_efficiency_guard tools.tests.test_agent_hooks tools.tests.test_toolchain` -> **PASS** (`Ran 54 tests in 19.057s`, `OK`).
- **Pinned `ae-python` tests (`tree-sitter-language-pack==0.9.1`):** `ae-python -m unittest -v tools.tests.test_ae_graph tools.tests.test_symbol_index` -> **PASS** (`Ran 32 tests in 6.414s`, `OK`).
- **Smoke & repo audits:** `make toolchain-smoke guidance-budget guidance-delta audit-self findings hygiene BASE=origin/main` -> **PASS**:
  - `toolchain-smoke` verified `uv`, `rg`, `jq`, `ae-jq`, `duckdb`, `ast-grep`, `ruff`, `symbol_index.py build`, `./tools/ae-graph doctor`, `./tools/ae-graph map`, and `ae-python -m unittest tools.tests.test_ae_graph tools.tests.test_symbol_index` (`Ran 32 tests in 6.046s`, `OK`).
  - `guidance-budget`: `default reading 2541/2547 words` (zero growth).
  - `guidance-delta`: `runtime guidance 83898 -> 83949 words; evidence units: 23 (pays for 3450)`.
  - `audit-self`: `last 2 commits: product 2`.
  - `findings`: `94 fixed (74 with a mutation proof), 5 addressed without proof, 7 declined, 0 open`.
  - `hygiene`: `clean`.
- **Mutation proofs:** `make prove` -> **PASS** (`prove: 159/159 rules guarded by tests that fail without them`, including `ae-graph-sparse-blob-fallback`, `ae-graph-turn0-head-check`, and `ae-graph-untracked-freshness`).
- **Independent behavioral probes (`ae-python` + `tempfile.TemporaryDirectory`):**
  - Confirmed `tree-sitter-language-pack` is `0.9.1` and `get_parser("csharp")` raises `ValueError` referencing `Language version 15` (matching `D1`).
  - `F1`: Python `SyntaxError` salvage under `ae-python` for unclosed paren (`['HalfWritten', 'ok_method']`), broken mid-class method (`['OuterCls', 'good_first', 'broken_mid', 'good_after']`), and broken class header (`['BrokenHeader', 'surviving_method', 'top_ok']`); `symbol_index._parse_python` returned identical salvaged symbol lists for all 3 cases.
  - `F3`: GDScript `extends Node\nfunc ((( broken !!!\n    return ???\n` under `ae-python` -> `parse_error=True`, `nodes=0`, `edges=1`; bare garbage `func ((( !!!\n` -> `parse_error=True`; valid Godot 4.x fixture -> `parse_error=False`.
  - Cleanups: `extractors_poly.extract_polyglot` uses `file:{relpath}` for C#/Java `IMPORTS`; `extractors._extract_sql` uses active `CREATE TABLE` name for `FOREIGN_KEY`; `store.sync_graph` recounts `SELECT COUNT(*) FROM edges` after overlays.
  - `C6`/`C7`/`C12` probe: all 10 `ae-graph` verbs emit line-1 `SCOPE repo=... branch=... head=... root=...` from an unrelated `cwd`; linked worktree query isolates branch/symbols with zero cross-worktree path/symbol leakage and zero tracked doc mutations; `repo_card.py` emits cold/warm `REPO_MAP` excluding `vendor/lib.min.js` and `app.min.js`.
  - `C8`/`D2` guard probe: `efficiency_guard.evaluate` allows `./tools/ae-graph map --repo .` and `python3 tools/ae_graph.py find foo --repo .`, and blocks `rg foo app.cjs` and `rg foo Player.cs` with `code_grep`.
- **Privacy & supply-chain scan:**
  - `git diff c21d88485a6b2ab36889b056669e5ac5ee8da762..HEAD` added lines and untracked `validation/reviews/ae-graph/` files: `0` matches for Unix/macOS/Windows home paths, host root paths, private workspace/repo names, hardware identifiers, or non-example emails.
  - Manifests: `0` disqualified packages; `tree-sitter-language-pack==0.9.1` remains pinned `<1.0`.

## Prior Findings & Cleanups Status

| Item | Status | Evidence |
| --- | --- | --- |
| `F1` (`C9`, `C16`) | Resolved | `tools/ae_graph/extractors_py.py` merges `_salvage_python_regex` into `_salvage_python_ts` deduplicated by `(name, start_line)`; verified under `ae-python`. |
| `F2` (`C3`, `C4`, `C5`, `C8`, `C9`) | Resolved | `tools/symbol_index.py` (schema `2`) indexes untracked non-ignored files, hashes dirty/untracked files with `blake2b`, streams unmaterialized tracked files via `BatchBlobReader`, extracts `.cjs` and `.cs` via fallback without ABI crash, and salvages Python `SyntaxError`. |
| `F3` (`C11`) | Resolved | `tools/ae_graph/extractors.py` sets `out.parse_error = bool(ts_has_err and not out.nodes)` (`BuiltinCoreProvider.version = "2.3"`). |
| Cleanup: `IMPORTS` source | Resolved | `tools/ae_graph/extractors_poly.py` uses `file:{relpath}`. |
| Cleanup: SQL `FOREIGN_KEY` source | Resolved | `tools/ae_graph/extractors.py` tracks active `CREATE TABLE` name (`cur_table`). |
| Cleanup: overlay edge count | Resolved | `tools/ae_graph/store.py` recounts `SELECT COUNT(*) FROM edges` after overlays. |

## Per-Criterion Matrix (`C1`–`C16` + `D1`/`D2`)

| Criterion | Status | Summary |
| --- | --- | --- |
| `C1` | Pass | `references/code-graph-interface-2026-12.md` documents all cited systems, issue IDs, licenses/archive statuses, and mitigations; `configs/toolchain/pyproject.toml` pins `tree-sitter-language-pack==0.9.1`. |
| `C2` | Pass | Pluggable `GraphProvider`/`OverlayProvider` protocols, single CLI interface, compact TSV + `--json`, overlay SPI verified. |
| `C3` | Pass | Untracked files indexed immediately in both `ae-graph` and `symbol_index.py`, honoring `.git/info/exclude`. |
| `C4` | Pass | Same-size, same-`mtime` edits detected via `blake2b` content hashing in both `ae-graph` and `symbol_index.py`. |
| `C5` | Pass | Sparse-checkout unmaterialized tracked files read via `git cat-file --batch` in both `ae-graph` and `symbol_index.py`. |
| `C6` | Pass | Mandatory line-1 `SCOPE repo=... branch=... head=... root=...` header across all 10 verbs and `[SYNCED_FROM ...]` provenance tagging verified. |
| `C7` | Pass | Linked worktrees queried from another `cwd` stay strictly isolated with separate checkout DBs, shared `blobs-v2.sqlite`, and zero doc mutations. |
| `C8` / `D1` / `D2` | Pass | `.cjs` indexed; `.cs` maps to `"csharp"` and falls back cleanly on pinned `0.9.1` ABI v15 `ValueError`; `efficiency_guard.py` blocks raw `rg` on `.cjs`/`.cs` while allowlisting `ae-graph`/`ae_graph.py`. |
| `C9` | Pass | Python `SyntaxError` salvage preserves declarations across Tree-sitter + regex merge in both `ae-graph` and `symbol_index.py`. |
| `C10` | Pass | Token-normalized FTS5 search matches `opening_art` / `OpeningArt` / `art manifest` / `openingartmanifest` to `OpeningArtManifest`. |
| `C11` | Pass | Valid Godot 4.x declarations stay `parse_error=False`; `extends`-plus-broken-syntax and garbage files report `parse_error=True`. |
| `C12` | Pass | `repo_card.py` integrates compact `REPO_MAP` and excludes `vendor/`, `third_party/`, `dist/`, `build/`, and minified/bundle JS artifacts from top-8 slots. |
| `C13` | Pass | `guidance-budget` reports `default reading 2541/2547 words` (zero growth). |
| `C14` | Pass | Shared content-addressed `blobs-v2.sqlite` (no `mtime`), `<=200`-entry `BEGIN IMMEDIATE` batches, single-startup `exec` shim, live freshness preserved. |
| `C15` | Pass | `make toolchain-smoke` runs offline against pinned `ae-python`, exercises `symbol_index.py build`, `ae-graph doctor`, `ae-graph map`, and both unit test modules cleanly. |
| `C16` | Pass | `make prove` passes `159/159` rules guarded, including all 3 `ae-graph-*` mutations. |

## Non-Blocking Observations

1. `tools/ae_graph/git_state.py:105` (and matching test) checks a pack-lock filename whose prefix could be generalized (e.g., via `.agent/synced-files.json` or `packs.lock.json`) in a future cleanup.
2. `tools/ae_graph/extractors.py:291-305` keeps `cur_table` across statements until the next `CREATE TABLE`; resetting it on non-table `CREATE` statements would tighten attribution for DDL containing `REFERENCES` inside views/functions.
3. In `_salvage_python_ts`, salvaged class methods emit `kind="func"` and unqualified `name`, acceptable for syntax-error salvage.
