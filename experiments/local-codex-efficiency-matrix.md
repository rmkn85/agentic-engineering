# Optional Local Codex experiment matrix

This is a menu of experiments for unresolved questions, **not a checklist to execute**.

Start with normal Codex behavior on real work. Run a comparison only when a concrete inefficiency or tradeoff needs evidence.

| Question | Baseline | Possible variant | Run only when... |
|---|---|---|---|
| Do custom instructions help? | current defaults | minimal targeted `AGENTS.md` rule | a repeated failure suggests the rule may pay for its context cost |
| Does a skill help? | no custom skill | on-demand skill | a recurring procedure is complex enough to justify reusable guidance |
| Are quiet tools valuable? | normal command output | save-full/log-summary wrapper | real outputs are materially polluting model context |
| Does repo indexing help? | native/default discovery | deterministic index | repeated discovery/search is consuming noticeable turns/context |
| Local or cloud? | current preferred mode | alternate mode | setup cost, parallelism, or machine availability makes the choice material |
| Explicit fan-out? | normal Codex behavior | 2/4/... agents | work is genuinely independent and critical-path speed matters |
| Explicit concurrency cap? | normal Codex behavior | lower cap | observed fan-out is exhausting quota/rate limits or causing coordination waste |
| Context/output limit? | platform default | custom limit | retained context/tool output is demonstrably excessive |

## Observed model choices on three maintenance and onboarding tasks

On 2026-12-10, six fresh sessions ran three paired tasks with identical prompts, fixture bytes, permissions and acceptance checks within each pair. Native traces confirmed the requested model and effort. All six answers passed without human rescue. Time runs from session creation to completion. Tokens include cached input and output. [Observed session counters](fixtures/routing-observations.json)

| Task | Sol 6.1 medium (seconds / tokens / commands) | Luna 6 low (seconds / tokens / commands) | Choice supported by this case |
|---|---:|---:|---|
| Follow a README to the source and run its native check | 24.93 / 165,020 / 4 | 22.18 / 189,098 / 8 | Luna low completed this routine lookup faster. Its command count excludes one failed observer launch. |
| Reconcile inclusive and partitioned usage counters across retries and child work | 27.07 / 170,054 / 5 | 26.24 / 260,798 / 6 | Both handled the accounting correctly. Sol used fewer tokens. The observed latency difference was under one second. |
| Resume interrupted work within the replacement provider's revision, data and spending constraints | 32.90 / 197,582 / 3 | 36.95 / 374,332 / 9 | Sol medium finished sooner, with fewer commands and tokens, and correctly rejected the unauthorized fallback. |

The handoff test scored reasoning over supplied records. A live provider switch needs separate verification. Each pair ran once, model and effort varied together, and attributable charges were unavailable. The separate twelve-task fixed-model comparison accepted Sol medium on every task in both arms, including the held-out case. It establishes capability on those tasks. It cannot rank an untested model or establish that a higher-tier coordinator paid for itself.

## Fan-out investigation

If explicit delegation is the question, increase concurrency gradually and stop as soon as marginal speedup no longer justifies duplicated model work. There is no value in exploring 16/32/64/150 agents merely to complete a curve.

The purpose of the experiment is to choose a simple operating rule for that workload, then stop experimenting.
