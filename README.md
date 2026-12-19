# Agentic Engineering

Practical, measurable techniques for accomplishing the **same agentic engineering task** with less model usage, less wall-clock time, less repeated computation, less human attention, and fewer retries.

This repository does **not** decide what product should be built, set product priorities, or grant scope and permission changes. The task, intended result, and quality bar are inputs. It guides efficient execution and technical delivery steering within that contract: the coordinator may revise the implementation approach, sequencing, decomposition and forecasts, but not silently change the requested outcome.

## Quick visual tour (for newcomers)

![Agentic Engineering — 6-slide visual tour: why, what, how, toolkit, before vs. after, and 60-second start](assets/newcomer-slideshow.gif)

Pause or zoom any slide: [1 · Why](assets/slides/01-why.svg) · [2 · What](assets/slides/02-what.svg) · [3 · How](assets/slides/03-how.svg) · [4 · Toolkit](assets/slides/04-toolkit.svg) · [5 · Impact](assets/slides/05-before-after.svg) · [6 · Quick start](assets/slides/06-start.svg)

<details>
<summary>Browse the 6 slides as text</summary>

| Slide | Focus | Takeaway |
| --- | --- | --- |
| [1](assets/slides/01-why.svg) | **Why** | Most wasted agent cost comes from log floods, blind searches, stale branch/retry loops, and bloated always-on prompts — not weak AI. |
| [2](assets/slides/02-what.svg) | **What** | A portable toolkit combining local zero-daemon CLIs (`tools/`), on-demand workflows (`skills/`), and measurable guardrails (`docs/`, `make`). |
| [3](assets/slides/03-how.svg) | **How** | Wrap the LLM in a deterministic loop: Turn-0 card → local tools → small exact slices for LLM judgment → bounded verification & progressive evidence. |
| [4](assets/slides/04-toolkit.svg) | **Toolkit** | `ae-graph` (live code graph), `quiet-run` (1-line log receipts), `ae-jq` (compact TSV), and `observation-recall.py` (sliced log lookup). |
| [5](assets/slides/05-before-after.svg) | **Impact** | Replace setup probing, raw `rg`, verbose test dumps, and pretty JSON with `REPO_MAP`, scoped graph queries, 1-line verdicts, and rounded TSV. |
| [6](assets/slides/06-start.svg) | **Quick start** | Start with standalone tools (`Bash` + Python 3.12+), install the Claude Code plugin, or clone beside any project and read `skills/efficient-execution/SKILL.md`. |

</details>

## Use it in your project

1. **Claude Code plugin.** `/plugin marketplace add rmkn85/agentic-engineering`, then `/plugin install agentic-engineering@agentic-engineering`. The skills in [`skills/`](skills/README.md) load on demand by their descriptions.
2. **Any other agent.** Clone this repository beside your project and point the agent at `skills/efficient-execution/SKILL.md`; see [portable skill routing](docs/adoption/overlays.md#portable-skill-routing). Keep the whole checkout: the skills link into `docs/` and call `tools/`.
3. **Tools alone.** `tools/quiet-run -- <test command>` keeps noisy output on disk and prints one line; `tools/observation-recall.py` reads slices of that log. Both need only Bash, Python 3.12+ and no packages.

Start with [`efficient-execution`](skills/efficient-execution/SKILL.md) (one page). Add the [entry template](templates/AGENTS.md) only when you want the finish gate and work audit in your repository.

## Optimization invariant

A claimed improvement is useful only if it preserves the required outcome and quality:

> same task + same success criteria + same quality bar → less total resource consumption

Resources include model input/output/reasoning tokens, cached-token ratio, quota/credits, tool-output context, model turns, wall time, local/cloud compute, repeated file reads/writes, repeated validation, retries, collisions, and human intervention.

## Core stance

Treat the model as the expensive probabilistic component inside a mostly deterministic engineering system.

- Spend model inference on judgment that actually requires it.
- Use deterministic local tools for exact search, indexing, hashing, moving, formatting, compilation, testing, filtering, and measurement.
- Cache semantic work and deterministic work independently.
- Keep model-visible output short; keep full evidence on disk and fetch it only when needed.
- Before substantial work, apply the [executor-routing checkpoint](docs/local-codex/subagents.md#executor-routing-checkpoint): choose exact tools, a bounded worker, the orchestrator, or a capability-selected specialist, and make that choice observable before the batch starts. The coordinator does not need to be the strongest model.
- Treat **instruction/context residency** as a resource decision: always-loaded rules must earn their recurring context cost; use scoped rules, on-demand skills, isolated worker context, or retrievable references when they are sufficient.
- Treat **source code as future agent context**: a fresh weaker coding model should be able to build a useful bounded mental model of touched code from the unit plus a small explicit contract/dependency context.
- Treat **runtime/build/test evidence as future agent context**: emit compact structured diagnostic state first, preserve deeper evidence behind stable references, and support offline postmortem navigation when the target is dead.
- Choose **model capability, execution surface, and usage pool independently**; the same model can have very different system economics in Chat, Work, local Codex, cloud Codex, or API use.
- Treat current platform defaults as a strong baseline; do not tune merely because a knob exists.
- Prefer mechanically favorable optimizations such as valid caching, warm deterministic state, concise model-visible logs, and exact local tools.
- Deviate from defaults only for a concrete reason; benchmark only when the tradeoff is non-obvious, consequential, or workload-dependent.
- Treat explicit large-scale orchestration and fan-out as costed choices, not signals of sophistication.

## Delivery steering

For substantial iterative work, the existing coordinator acts as a Technical Delivery Lead using [`steering-delivery`](skills/steering-delivery/SKILL.md). At checkpoints it compares verified progress and resource use with the authorized outcome, changes an ineffective next action when justified, updates the forecast and active worker briefs, and continues without a routine user nudge. It can also decide that difficult work deserves another bounded investment or that accepted work is complete.

Decision explanations and subsequent effect belong in existing task history or coherent commit messages, **not source code, code comments, configurations or generated product artifacts**. Keep spending authority separate from forecasts and elapsed time separate from active effort, tokens, calls, expenditure and rework. See [records and adoption](docs/execution/delivery-steering.md) and [behavioral trials](experiments/delivery-steering.md). No permanent manager agent, parallel tracker or background service is required; skill availability is not proof of host invocation or effectiveness.

## Efficiency control plane

For long-running work with consequential handoffs, the
[outcome-control adoption guide](docs/adoption/outcome-controls.md) binds current
authority, exact evidence, task transitions, feedback decisions and recoverable
resources to native commands. It includes a research-to-control map and executable
negative cases. The [primary-source index](references/outcome-control-source-map.md)
keeps software management and coding-agent research retrievable without enlarging
the ordinary instruction stack. Run `make control-trial` to exercise the local
reference installation; real host adoption and product acceptance remain explicit.

The September 2026 frontier synthesis is captured in [`docs/principles/efficiency-control-plane.md`](docs/principles/efficiency-control-plane.md). It turns recent work on observation handles, prompt-prefix stability, bounded recovery, thin model routing, action fusion, and context management into portable decision rules that require no new framework or model.

Two concrete companion guides are [observation economy](docs/execution/observation-economy.md) and [bounded recovery](docs/execution/bounded-recovery.md). For prompt-cache hygiene, see [prompt-prefix stability](docs/local-codex/prefix-stability.md). The deeper research provenance stays outside the normal runtime path in [`references/agentic-efficiency-frontier-2026-09.md`](references/agentic-efficiency-frontier-2026-09.md).

## Code is persistent context

For coding/refactoring tasks, see [`docs/code/agent-legible-code.md`](docs/code/agent-legible-code.md). It distills practices that make future work cheaper to localize, mentally model, modify, validate, and debug without turning “AI-friendly code” into another style religion.

The primary target is **bounded mental-model construction**, not smallest LOC and not formal proof. A weak/fresh coding model should be able to predict representative paths, state changes, results, side effects, failures, and important dependencies without repository archaeology or a large reasoning budget.

That usually favors semantic locality, cohesive functions/modules, information-hiding boundaries, explicit dependency direction and state, mentally enumerable control flow, resilient behavior-level tests, useful diagnostics, and conventional machine-enforced formatting. Excessive micro-functions, speculative interfaces, reflection, hidden dependency injection, brittle mocks, duplicated comments, and long semantic-hop chains can do the opposite.

Use [`templates/source-AGENTS-agent-legible.md`](templates/source-AGENTS-agent-legible.md) as a compact source-tree rule set when the harness supports scoped/nested instructions. The deeper research remains out of the normal runtime path.

Claims about agent savings should be tested on representative maintenance work. [`experiments/agent-legibility.md`](experiments/agent-legibility.md) includes a weak-reader semantic test plus localization context, dependency hops, edit radius, turns/tools, validation/recovery effort, and the same outcome gate.

## Runtime evidence is persistent context too

Even correct code runs inside changing environments and eventually emits failures, warnings, build/test output, traces, profiles and crash artifacts that another agent must inspect.

The runtime-feedback methodology in [`docs/runtime/`](docs/runtime/README.md) applies the same context economics to that evidence:

```text
compact outcome / beacon
        ↓
structured diagnostic capsule or postmortem manifest
        ↓
focused correlated evidence
        ↓
retained raw artifact
```

Do not delete raw evidence merely to save tokens. Make it **progressively addressable** so an agent opens only what the current hypothesis needs.

A crashed target is a first-class case. [`docs/runtime/postmortem-bundles.md`](docs/runtime/postmortem-bundles.md) defines an offline evidence bundle whose manifest links to progressively deeper files such as application-stack slices, recent structured events, environment deltas, traces, minidumps, cores, heap dumps and full logs. Live queries can help when available but are never assumed.

Use [`skills/instrumenting-runtime-feedback/SKILL.md`](skills/instrumenting-runtime-feedback/SKILL.md) when designing the producer and [`skills/diagnosing-runtime-failure/SKILL.md`](skills/diagnosing-runtime-failure/SKILL.md) when consuming failure evidence. [`experiments/diagnostic-feedback.md`](experiments/diagnostic-feedback.md) compares raw-first and progressive evidence at the same diagnostic quality bar.

## Two knowledge layers

The repository deliberately separates **what execution agents should normally read** from **what maintainers may need when improving the methodology**.

### Operational corpus

Start with [`docs/agent-corpus/README.md`](docs/agent-corpus/README.md). It contains the small execution kernel and points to deeper operational guidance only when a decision needs it.

This avoids turning the repository itself into the failure mode it warns about: a giant instruction manual that crowds out the task.

### Research/reference archive

[`references/`](references/README.md) preserves external framework notes, source links, competing approaches, historical rationale, and research depth. Ordinary execution agents should **not** recursively crawl it. It exists so concision does not destroy useful research.

## Quick adoption

For a fresh checkout, read this entry, inspect the [native trial source](tools/check-fresh.py),
and run `make check`. `make contributor-trial` repeats that command from cold/stale
committed checkouts and verifies this navigation route. It proves executable
source access and verification, not agent comprehension or product acceptance.
For an existing checkout, `make adoption-inventory` calls the read-only
[inventory source](tools/lifecycle_inventory.py); see the
[newcomer lifecycle route](docs/adoption/newcomer-contract.md#lifecycle-entry-by-repository-state).

For teams that want immediate improvements without changing their architecture or agent framework, use [`docs/adoption/quick-wins.md`](docs/adoption/quick-wins.md).

The first steps are intentionally boring: inspect instruction footprint, quiet noisy tool output, route exact work to exact tools, stop rereading unchanged state, keep validation proportional, and benchmark only the uncertain choices.

## Start here

The first concrete methodology is the [Local Codex Efficiency Stack](docs/local-codex/README.md), designed around a warm local checkout and a measurable Codex CLI while remaining editor- and operating-system-independent.

Before choosing that surface for a task, see [execution surfaces and usage pools](docs/execution/surface-and-pool-selection.md): Chat, Work, local Codex, cloud Codex, and API usage can offer similar model capability while differing substantially in repository state, tool affordances, and which allowance pays for the work.

The local stack includes:

- [local CLI and editor setup](docs/local-codex/local-cli-editor.md)
- [context and cache economics](docs/local-codex/context-caching.md)
- [deterministic repo tooling and concise logs](docs/local-codex/tooling.md)
- [prompt / AGENTS.md / rule / skill discipline](docs/local-codex/prompts-skills-agents.md)
- [portable skill adoption across repositories and hosts](docs/adoption/overlays.md#portable-skill-routing)
- [cost-aware delegation and subagent economics](docs/local-codex/subagents.md)
- [agent-legible code](docs/code/agent-legible-code.md)
- [runtime diagnostic feedback](docs/runtime/README.md)
- [runtime E2E readiness and evidence boundaries](docs/runtime/e2e-readiness.md)
- [defaults before overrides](docs/principles/defaults-before-overrides.md)
- [measurement and benchmarking as decision aids](docs/local-codex/benchmarking.md)
- [instruction/context adherence protocol](experiments/instruction-context-adherence.md)
- [agent-legibility comparison protocol](experiments/agent-legibility.md)
- [diagnostic-feedback comparison protocol](experiments/diagnostic-feedback.md)
- [optional experiment matrix](experiments/local-codex-efficiency-matrix.md)
- [sample Codex config](configs/codex/efficient-local.config.toml)
- [minimal global AGENTS.md](templates/global-AGENTS-efficient.md)
- [source-scoped agent-legibility template](templates/source-AGENTS-agent-legible.md)
- [optional efficiency skill](skills/efficient-execution/SKILL.md)
- [checkpoint delivery-steering skill](skills/steering-delivery/SKILL.md)
- tools for [quiet command execution](tools/quiet-run), [verified observation recall](tools/observation-recall.py), [repo inventory](tools/repo-index.py), [instruction-footprint inventory](tools/instruction-footprint.py), and [Codex JSONL benchmark capture](tools/codex-bench.py)

## Repository map

- `docs/agent-corpus/` — small default reading corpus for execution agents
- `docs/code/` — source-structure guidance for cheap future agent maintenance
- `docs/runtime/` — runtime/build/test diagnostic feedback and offline postmortem evidence
- `docs/principles/` — durable concepts
- `docs/execution/` — execution mechanisms and surface/resource selection
- `docs/local-codex/` — concrete local Codex efficiency methodology
- `docs/collaboration/` — concurrency and ownership
- `docs/measurement/` — reusable metrics
- `docs/evidence/` — how observations become shared practices
- `docs/adoption/` — low-friction adoption and local overlays
- `experiments/` — behavioral and economic comparisons
- `configs/` — conservative configuration examples
- `templates/` — small reusable instruction templates, including source-scoped code guidance
- `skills/` — optional on-demand workflows
- `tools/` — deterministic helpers that keep work out of the LLM
- `references/` — external research/provenance; not normal runtime context

## Evidence rule

Guidance is categorized as one of:

1. **documented behavior** — supported by current vendor/tool documentation;
2. **measured result** — observed directly, with a controlled benchmark when one is useful;
3. **engineering hypothesis** — plausible and worth testing, but not yet proven.

Avoid turning a local anecdote into a universal rule. Measurement should resolve uncertainty, not become ceremony. If a current default already works well, leave it alone until there is a reason to change it.
