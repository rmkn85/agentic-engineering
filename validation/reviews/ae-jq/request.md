# Request

Provide a thin drop-in `jq` wrapper (`ae-jq`) that accepts standard `jq` filters and automatically formats output for minimal agent token usage: auto-TSV with a single header row for uniform object maps/arrays, compact `k=v` for flat single objects, smart float rounding without zeroing tiny non-zero values, finite execution timeout, and bounded stdout with recallable spill logs. Ship it inside the pinned toolchain, enforce compact/raw `jq` or `ae-jq` in `efficiency_guard.py`, update the Turn-0 Runtime Card and `toolchain-smoke`, and verify without exceeding guidance budget.
