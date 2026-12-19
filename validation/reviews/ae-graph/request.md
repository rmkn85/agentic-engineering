# Request

Document the researched industry failure modes, license/supply-chain audit, and unified pluggable code-graph specification in `references/`, and implement the Phase 1 MVP (`ae-graph`) with a single stable interface prioritized strictly as:

1. **P1 — Correctness & state fidelity:** Agents must never implement duplicate/wrong code because they cannot find code they just wrote, or because they silently queried the wrong branch, linked worktree, or synced copy.
2. **P2 — Token efficiency:** Minimize discovery turns and context re-billing via a compact Turn-0 `REPO_MAP` and terse TSV pull queries.
3. **P3 — Performance:** Use shared immutable content-addressed caching, single-startup shims, and batched SQLite writes without compromising P1.

Cover the pluggable `GraphProvider` / `OverlayProvider` SPI, zero `default_reading` guidance-budget growth, `efficiency_guard.py` allowlisting, `symbol_index.py` blind-spot fixes, Turn-0 `repo_card.py` integration, `toolchain-smoke`, and mutation-guarded regression tests.
