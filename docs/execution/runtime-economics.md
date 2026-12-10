# Local route selection and operation accounting

These stdlib helpers turn native observations into deterministic decisions. They
make no provider calls, change no host configuration and grant no authority.
The tests prove local decisions, not autonomous adoption by an external harness,
a vendor's billing semantics or measured savings. Native owners supply current
observations and perform dispatch through their existing authorized activities.

## Select an authorized route

```sh
python3 tools/control_runtime.py route --request examples/runtime-controls/route-request.json
```

The Python interface is `select_route(request, observed=None)` in
`tools/route_runtime.py`. The standalone CLI also supports `--request`,
`--observed` and `--previous`; the existing runtime CLI uses `--observation` for
observed controls. Run it on initial selection, delegation, diagnosed retry,
quota change and resume; set `phase` to `initial|delegate|retry|quota|resume`.
Every call rechecks current authority and availability. Non-initial calls require
`--previous` with a selected/verified route receipt, the same immutable
`sourceRevision`, authority revision and `nextCheck`. Spend pools may narrow but
cannot widen; data classification and other constraints cannot change. A ceiling
cannot rise and cumulative spending cannot decrease. Changed authority or a
changed continuation contract requires reconciliation through the native owner;
this helper cannot authorize that change. No prior selection grants
authority for a later call. Example request:

```json
{
  "phase": "initial",
  "sourceRevision": "immutable-source-revision",
  "authorityRevision": "owner-revision-2",
  "currentRevision": "owner-revision-2",
  "nextCheck": "before native dispatch",
  "constraints": {
    "spendPools": ["included"],
    "dataClasses": ["restricted"],
    "maxSpend": "10",
    "spent": "7",
    "spendUnit": "credits"
  },
  "routes": [{
    "id": "engineering",
    "model": "authorized-model",
    "effort": "medium",
    "provider": "authorized-provider",
    "harness": "authorized-harness",
    "supported": {"model": true, "effort": true, "provider": true, "harness": true},
    "authorized": true,
    "authorityRevision": "owner-revision-2",
    "available": true,
    "spendPool": "included",
    "dataClasses": ["restricted"],
    "estimatedCharge": "2",
    "spendUnit": "credits",
    "priority": 0
  }]
}
```

`routes` enumerates the complete owner-authorized combinations; do not construct a
Cartesian product of separately allowed controls. Each route needs a unique id,
explicit authorization at the current revision, observed availability and support
for all four controls. A route's allowed data classes must cover the task's data;
its pool must be allowed. Unknowns deny eligibility. For an optional spend ceiling,
`spent + estimatedCharge` must fit `maxSpend` in the same declared unit. Estimates
cannot enforce a hard billing cap, account for undeclared concurrent spending or
replace native quota/cancellation controls. Omit a ceiling only when no such
ceiling applies; do not invent one. Preserve other owner constraints in the
request for the native adapter to enforce, including deadline/reset stops and
restricted operations. This helper enforces only the fields described here.

Selection uses lowest owner-supplied integer `priority`, then id for a stable tie.
It never guesses a model's competence or compares currencies/credit pools.
A native failure or quota event updates observations before selection; retries
never automatically escalate capability, effort or spending. The receipt preserves
`authorityRevision`, `nextCheck` and the full `constraints` object unchanged,
reports rejected routes, and separates `requested` from `observed`. Missing observed
controls stay unknown. `runtimeMatches` compares only these four controls; matching
strings do not prove provider identity or that a host actually honored them.
With no observation, an initial decision is `selected` for launch. With complete
matching observation it is `verified`. A known mismatch halts even an initial
selection; missing or mismatched observed controls halt every continuation.
`blocked` means no eligible route or an invalid continuation boundary. Exit 1
means blocked/halted; exit 2 means invalid input. The caller must preserve
these receipts within existing task evidence and reconcile current constraints
before dispatch; JSON is an observation, not authentication.

## Account for the complete operation

`usage_accounting.aggregate(events)` accepts an event array. A native adapter may
write it as `operation-usage.json` in the benchmark run directory. The benchmark
retains the result under `metrics.operation_usage`; comparison prefers that scope
rather than adding it to the legacy worker totals. Without a sidecar, existing
metrics and their legacy missing-field safeguards still work. An invalid sidecar
remains unavailable rather than silently falling back to a smaller worker total.

```json
[{
  "id": "response-1",
  "kind": "retry",
  "covers": [],
  "inputAccounting": "partitioned",
  "outputAccounting": "inclusive",
  "usage": {
    "input_tokens": 100,
    "cached_input_tokens": 20,
    "output_tokens": 30,
    "reasoning_output_tokens": 10
  },
  "cost": {
    "actual": {"amount": "0.02", "currency": "USD"},
    "estimated": {"amount": "0.03", "currency": "USD"}
  }
}]
```

Here canonical input is 120 and canonical output is 30. `inclusive` means the
named total already contains cached input or reasoning output; `partitioned`
means it excludes that component. Never infer these semantics from a vendor name.
Reasoning and cached counts remain separate informational columns, not extra
charges. Unknown semantics produce unknown canonical totals. Inclusive totals
remain known when only their cached/reasoning subsets are missing; partitioned
totals need both components. Missing subsets always remain visibly unavailable.
Legacy CLI per-turn data retains its historical accounting convention; no new
semantics are guessed for old traces.

An event's `covers` lists other event ids already included in its aggregate;
coverage is transitive. Covered events remain visible in event/child/retry counts
but are charged once through the aggregate. Independent events have empty covers.
All covered events must be present. Identical repeated ids deduplicate; conflicting
ids, cycles, missing covered events or overlapping independent aggregates make
the total unavailable. Every retry and child invocation belongs in the array,
including failed/cancelled attempts. Status never removes its cost. An adapter is
responsible for complete operation boundaries and honest coverage; an omitted
unknown invocation cannot be discovered from this array alone.

Actual and estimated costs aggregate separately over the selected disjoint
partition. Each needs complete nonnegative amounts in one currency; absent or mixed
currencies stay unavailable. Neither replaces the other. Prices belong to the
same event coverage as its tokens. The comparison shows both recorded columns;
optional CLI token rates remain a separately labeled API-equivalent estimate,
using uncached input, cached input and canonical output exactly once. Such an
estimate does not measure subscription charges or allowance depletion.

Run `python3 -m unittest discover -s tools/tests -p test_runtime_economics.py` and
`python3 -m unittest discover -s tools/tests -p test_bench_reporting.py`.
