# Deterministic tooling and concise output

## Objective

Anything that can be computed exactly without model inference should normally be computed exactly without model inference.

This does not mean “never let the model inspect code.” It means do not spend model turns rediscovering facts a local tool already knows.

## Retrieval ladder

Use the cheapest adequate representation first:

1. **Turn-0 Runtime Card & Git metadata** — `repo_card.py` (entrypoints, lint caps, toolchain status), tracked files, blob IDs.
2. **Code-graph / AST / Symbol / DDL index** — `{ae}/ae-graph` (`map`, `find`, `outline`, `callers`, `callees`, `impact`, `neighbors`, `routes`, `schema`, `doctor`; `tools/symbol_index.py` remains backwards-compatible) and `ast-grep` (`sg`). Every `ae-graph` query prints `SCOPE repo=... branch=... head=... root=...`, reconciles dirty/untracked files synchronously by content hash, reads unmaterialized sparse-worktree blobs via `git cat-file --batch`, falls back to CST salvage on `SyntaxError`, tags synced files `[SYNCED_FROM ...]`, and defaults `impact` to `tier <= glue`. See [`references/code-graph-interface-2026-12.md`](../../references/code-graph-interface-2026-12.md).
3. **Structured data reduction** — `ae-jq` (auto-TSV, smart float rounding, bounded spill logs; drop-in `jq`), `duckdb` (CSV/TSV/Parquet/SQLite aggregations), `compact_probe.py`.
4. **Non-code text search** — `rg` only on logs, docs, or single non-code files (never raw `find` or code `rg`).
5. **Bounded line ranges** — `observation-recall.py` for logs; narrow line slices for source.
6. **Full file content** — only when semantic reasoning actually needs it.

## Pinned standard toolchain & hooks

- `tools/toolchain.py prepare|doctor`: hash-pinned cross-platform bootstrap (`uv`, `rg`, `jq`, `duckdb`, `ast-grep`, `tree-sitter-language-pack`, `ruff`, `ae-python`). Requires Python 3.12+.
- `tools/repo_card.py`: Turn-0 runtime card injected by `SessionStart` hooks.
- `tools/post_edit_check.py`: immediate single-file lint check on `PostToolUse` (silent when clean; compact `file:line:code` on failure).
- `tools/efficiency_guard.py`: bounded-by-default `PreToolUse` gate requiring `quiet-run --` for unbounded commands, blocking `.venv`/`which` probing, raw `find`/code `rg`, and polling loops, with a 3-strike `LOOP_STOP` circuit breaker and `.agent-cache/hook-incidents.jsonl` logging.
- `tools/adopt_efficiency.py`: installs/merges all 4 host hook configs and checks readiness in one command.
  - **Host capability matrix:** Antigravity (`SessionStart`, `PreToolUse`, `PostToolUse` via `PreInvocation` `.agent-cache/pending-lint.txt` queue, `Stop`), Claude Code (`SessionStart`, `PreToolUse`, synchronous `PostToolUse`, `Stop`), Codex (`SessionStart`, `PreToolUse`, `Stop`; relies on `quiet-run`/explicit post-edit checks because Codex lacks native `PostToolUse`), Cursor (`sessionStart`, `beforeShellExecution`; relies on `quiet-run` and manual finish check because Cursor v1 hooks lack `PostToolUse`/`Stop`).

The model may still need every file for a specific task. In that case the index is still useful **after** the first read, so later reference questions do not force unnecessary rereads.

## Tier-0 repo inventory

`tools/repo-index.py` builds a generic JSONL inventory from Git-tracked files using Git blob IDs, sizes, extensions, and line counts. It does not use an LLM.

```bash
python3 tools/repo-index.py --repo . --output .agent-cache/repo-index.jsonl
```

Use richer language-specific indexes where they exist. Do not replace a compiler-quality symbol graph with embeddings just because embeddings sound agentic.

## Quiet command protocol

Full logs belong on disk. Model-visible output should answer:

- did it succeed?
- what failed?
- what compact evidence should be inspected next?
- where is the full evidence if deeper inspection is needed?

`tools/quiet-run` implements a minimal layered version of that pattern:

```bash
tools/quiet-run -- pytest -q
tools/quiet-run -- cargo test
tools/quiet-run -- npm test
```

Each run writes a small bundle under `.agent-cache/logs/`:

```text
<run>/
  manifest.json
  failure-excerpt.log   # failures only
  full.log
```

On success it prints one compact line. On failure it still prints one compact line, pointing to the manifest, retained failure excerpt and full log. The excerpt is **not** pasted automatically into model context unless `QUIET_RUN_INLINE_FAILURE=1` is explicitly set.

The manifest records SHA-256 for each retained artifact. [`observation-recall.py`](../../tools/observation-recall.py) verifies that receipt before returning an exact bounded line slice, byte slice, or literal search result. This makes a compact observation restorable without assuming that the summary captured every relevant detail. The local bundle must still exist; a hash alone cannot restore a deleted artifact.

The agent should inspect progressively:

```text
status / manifest
-> failure excerpt if needed
-> verified targeted recall or `rg`/`sed`/parser slice of full log
-> whole full log only when necessary
```

For processes that can terminate completely, use the same idea at larger scale: [`../runtime/postmortem-bundles.md`](../runtime/postmortem-bundles.md) defines a manifest that can link to focused stack/event/environment/trace artifacts and then to minidumps/cores/heap dumps/full logs without requiring the dead process to answer queries.

## Prefer native structured protocols over terminal scraping

If a tool already emits a stable machine-readable protocol, use it before parsing styled console output.

Examples include:

- compiler/linter JSON diagnostics;
- JUnit or equivalent structured test reports;
- SARIF static-analysis findings;
- Bazel Build Event Protocol / build-event services;
- OTLP/OpenTelemetry telemetry;
- profiler/dump query tools that can extract top/relevant records without rendering the whole artifact.

Reduce structured output deterministically to stable failed identities, locations, codes, counts and artifact references before involving a model.

## Tool-schema disclosure

When a task repeatedly sends a large MCP tool catalog, measure the actual schema context before adding a proxy. Progressive disclosure can expose a small tool facade and fetch only the chosen full schema. [`mcp-compressor`](https://github.com/atlassian-labs/mcp-compressor) is one optional implementation; our [synthetic fixture trial](../../experiments/harness-tool-trials-2026-09-24.md#mcp-schema-compression-conditional-experiment) confirmed smaller serialized listings and exact invocation on one selected tool. It did not measure model-token savings or task acceptance.

For a real comparison, hold task, model, tool permissions and acceptance fixed. Count the extra schema lookup, selection mistakes, fresh and cached input, latency and total cost. Use a compressed route only if accepted work improves after those costs. Small catalogs or seldom-used MCP tasks may not repay the extra indirection.

## Prefer structured summaries

Examples:

```bash
git status --short
git diff --name-status
git diff --stat
rg -l 'SymbolName'
```

before dumping:

```bash
git diff
rg 'SymbolName' .
```

For compiler/test tools, prefer machine-readable or terse modes and locally reduce them to `file:line:code:message` or another project-stable schema where possible.

## Validation ladder

A generic efficient validation sequence is:

```text
syntax/parse
-> formatter/lint for affected units
-> type/compile affected units
-> affected tests
-> broader integration checks at a meaningful boundary
-> one final full validation when the task requires it
```

Repeat broad checks only when new changes or evidence invalidate the previous result.

Current OpenAI model guidance explicitly recommends calibrating test scope and avoiding repeated broad testing when already-passing checks have not been invalidated.

## Tool-output measurement

For each benchmark, record at least:

- number of command executions
- bytes of raw stdout/stderr saved locally
- bytes/lines actually emitted back to the model where measurable
- number and total size of diagnostic artifacts opened by the model
- failed command count
- repeated identical commands
- repeated broad test runs

A tuned system should often increase local retained evidence while **decreasing model-visible diagnostic tokens**. That is a win when diagnosis/acceptance remains non-inferior: evidence is preserved without forcing the model to ingest it.
