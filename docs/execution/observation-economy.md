# Observation economy: compact receipts, restorable evidence

Tool output is often much larger than the decision it supports. Replaying full logs, search results, traces, diffs, or command output through later model turns converts evidence retention into recurring token cost.

```text
producer
  ↓
full evidence retained outside active context
  ↓
compact receipt / index / stable reference
  ↓ if needed
targeted exact retrieval
  ↓ only when necessary
broader artifact inspection
```

## Core rule

**Compress representation, not evidence.**

Do not delete the raw artifact merely to make the prompt smaller. Make it progressively addressable so the model can recover exact evidence when a later decision needs it.

## Useful receipt fields

Depending on the artifact, retain only fields that help decide whether deeper inspection is necessary:

- status: pass/fail/partial;
- stable path or handle;
- byte/line count;
- checksum or revision identity when staleness matters;
- bounded preview;
- structured failure count/index;
- command or producer identity;
- retrieval methods such as line range, grep, test name, trace/span ID, or artifact-relative path;
- known limitations or omitted scope.

Example:

```json
{
  "type": "observation_ref",
  "id": "obs:sha256:<digest>",
  "bytes": 1834921,
  "summary": "pytest: 7 failed / 814 passed",
  "index": [
    {"kind": "failure", "key": "test_cache.py::test_invalidate", "line": 8821}
  ],
  "retrieval": {
    "path": ".agent/evidence/<digest>.txt",
    "supports": ["lines", "grep"]
  }
}
```

The exact schema is optional. The invariant is not.

## Small output stays inline

Externalization has overhead. Keep a small result inline when it is already concise, exact content is decision-critical, or artifact creation/retrieval would cost more than retaining it.

Use artifact-backed receipts when output is large, repetitive, or likely to survive across several turns/phases.

## Retrieve exact evidence before semantic summaries

Prefer deterministic retrieval when practical:

1. structured index lookup;
2. exact identifier/test/path lookup;
3. grep/search;
4. bounded line/byte range;
5. broader artifact read;
6. semantic summarization only when exact retrieval cannot answer efficiently.

A model-generated summary can help navigation, but it is not a substitute for preserving the source.

## Coverage belongs to the observation

Retain selection/range, source identity, returned extent and known limits when
retrieving bounded output. Distinguish complete coverage, known remaining results
and unknown remaining coverage; expose continuation where supported. An exact
limit can require another probe to determine whether more exists. A first page,
file slice or capped search cannot establish global absence or complete authority.
Follow a connector's pagination contract to the needed coverage; a local file
receipt cannot prove remote pagination. Narrow a claim when complete retrieval is
unavailable. Preserve ordinary byte output when adding optional receipt metadata.

For claims that depend on execution, use the [delivery claim boundary](direct-delivery.md#scope-delivery-claims-independently);
a process-only receipt cannot supply a missing native substantive verdict.

## Lifecycle and invalidation

A stable reference is useful only while its identity is trustworthy. Record enough information to answer:

- which run/revision produced this artifact?
- did an input that can affect it change?
- is it session-local or durable?
- can the exact source still be retrieved?
- has a newer artifact superseded it?

When a relevant input changes, mark the prior observation stale rather than silently presenting it as current. Mutable observations such as service availability, permissions and renderer capability also need observation time and the conditions requiring a new probe. A changed deployment, session, access profile or relevant dependency can invalidate them without a source edit. Probe the affected fact cheaply before making it a current blocker; do not impose blanket expiry times on immutable evidence or repeatedly reread unchanged sources.

Hash verification proves retained bytes, not current applicability. Bind the
existing run/handoff to the tested source/candidate and compare it with the
current candidate before reusing the result. A valid old log remains historical
evidence after source changes; `observation-recall.py` does not infer freshness.

## Chat handoffs

Lead with the action authorized now, its authority limit, and the result to
return. For a status handoff, lead with the verified user-visible result or gap.
Give a fresh recipient the scope and acceptance needed to act. State each
decisive fact once. Keep later-phase runbooks and signed evidence in their
existing review or record. Carry its reference and any identifier needed to
act or verify. Cut details that leave scope, authority, and acceptance intact.

Give each action one reachable owner. If a request arrives again, check the
existing assignment or send before forwarding it. Route distinct actions to
their owners and link to the same review or decision. Send each handoff once
through an authorized route. Follow up when the recipient's action, blocker, or
evidence changes or delivery fails. Keep the final report self-contained for its
audience.

### Worker handoffs

In worker returns, include material scope changes, validation status, untested
limits, and open decisions. Keep evidence retrievable through integration. Send
full transcripts or logs only when the coordinator needs them.

## Before compaction

Persist:

- task/acceptance criteria;
- accepted decisions;
- completed units;
- relevant hashes/revisions;
- validation results;
- unresolved failures;
- stable evidence references;
- invalidated/rejected decisions that must not be rediscovered.

Compaction may shorten the conversation; durable evidence makes it reconstructable.

## Failure modes

**Over-eager truncation:** a preview hides the useful error. Retain the full artifact and expose targeted retrieval.

`quiet-run`'s failure excerpt is the final 80 lines by default, not a complete
failure index. Use `python3 tools/observation-recall.py MANIFEST --find EXACT_ID`
or `--lines START:COUNT` on `full-log` when the cause is earlier. Hash mismatch
blocks recall; repair the evidence route rather than using unverified bytes as
the same observation.

Compact reports preserve negation, uncertainty, units, conditions/exceptions,
exact IDs, source and owner, and individual check states. Missing data, measured
zero, an uncertain estimate and a negative result must remain distinguishable.
For example, “unit checks passed; render/device/integration unrun” does not close
those other gates. Use fuller reasoning when a compact form would obscure the
condition, source coverage or acceptance gap. See the
[scoped compression cases](../../experiments/instruction-context-adherence.md#scoped-compression-and-evidence-recall).

**Stale handle:** a receipt points to an older revision. Include revision/hash identity and explicit invalidation.

**Summary becomes authority:** a semantic summary silently replaces original evidence. Resolve disputed or exact claims against the source artifact.

**Artifact sprawl:** everything becomes retained forever. Use session-local retention by default; promote only evidence that must survive the boundary.

## Measurement

When this optimization is material, compare:

```text
raw_tool_bytes
model_visible_tool_bytes
fresh_input_tokens
repeated_observation_bytes
targeted_retrieval_count
model_turns
wall_time
acceptance_result
```

A good observation layer reduces recurring model-visible evidence without degrading later exact recall or task acceptance.

## Deterministic observation tools

Use deterministic scripts in [the tool suite](../../tools/README.md) before broad directory scans, full-file reads, or unparsed log dumps:

- `symbol_index.py`: incremental SQLite index for symbols, environment reads, and Makefile targets.
- `telemetry_bin.py`: SHA-256-verified float32 `ATB1` telemetry with local percentile/regression verdicts.
- `compact_probe.py`: compact directory/media checks and regex-verified command logs compatible with `observation-recall.py`.
- `usage_audit.py`: offline transcript scanner reporting six observation-waste metrics.

Do not substitute compact summaries for exact source verification when diagnosing a failure.
