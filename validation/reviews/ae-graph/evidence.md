# Failure Evidence & Industry References (Neutralized)

1. **Stale / missing newly written code:** Existing flat `symbol_index.py` enumerated only `git ls-files -s -z` (missing untracked files until `git add`), dropped tracked files outside sparse-checkout cones as `lang=skip`, and relied on `mtime`/size without content hashing (missing same-second, same-byte-length edits).
2. **Silent blind spots:** `efficiency_guard.py` blocked `rg` on `.cjs` and `.cs`, while `symbol_index.py` omitted `.cjs` and mapped `.cs` to `"c_sharp"` instead of `"csharp"`; additionally, `tree-sitter-language-pack==0.9.1` raises `ValueError: Incompatible Language version 15. Must be between 13 and 14` when loading its bundled `csharp` grammar against the pinned runtime.
3. **Python syntax-error blindness & naming-mismatch duplicates:** Half-written Python files caused `ast.parse` `SyntaxError` dropping all symbols, and substring-only search missed token-equivalent names (`opening_art` vs `OpeningArtManifest`).
4. **Wrong-branch / worktree / synced-copy confusion:** Queries lacked a mandatory `SCOPE` header showing `repo`, `branch`, `head`, and `root`; Turn-0 `RUNTIME_CARD` carried no architectural `REPO_MAP`; synced/vendored files were untagged.
5. **External tool traps to avoid (2026-12-19 review):**
   - Claude Code: abandoned local vector RAG due to staleness/drift on edits and branch switches.
   - Cursor: worktree index duplication friction without commit-anchored Merkle + overlay split.
   - Aider `repomap`: `mtime`-keyed `diskcache` stale-branch risk across colliding timestamps.
   - `codebase-memory-mcp`: worktree duplication (`#351`), `.git/info/exclude` OOM (`#489`), FastAPI nested-prefix collisions (`#678`, `#1133`, `#2945`).
   - `GitNexus`: `PolyForm-Noncommercial-1.0.0`, worktree slug identity & doc mutation (`#1259`).
   - `serena`: `GPL-3.0`, absolute-path cache poisoning across worktrees, startup-`cwd` session lock-in, unpinned runtime LSP auto-downloads (`solidlsp`/`multilspy`).
   - `SCIP`/`Zoekt`: committed-branch blindness when used as primary layer instead of overlay.
   - `tree-sitter-language-pack >= 1.0`: on-demand runtime grammar downloads; `sqlglot[c]`: native mypyc wheels; `kuzu` & `stack-graphs`: archived 2025.
6. **Turn-0 noise & false alarms:** Real Godot 4.x repositories triggered false `has_error` warnings from the bundled `gdscript` grammar when declarations were salvaged, and minified/vendor bundles polluted top-8 PageRank slots.
