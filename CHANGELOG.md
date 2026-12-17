# Changelog

## Unreleased

- `efficient-execution` is now a one-page, vendor-neutral procedure for any
  engineering task. Its delegation, model/effort, worker-lifetime, dispatch and
  usage steps moved unchanged to the new `orchestrating-workers` skill. The
  repository is installable as a Claude Code plugin (`.claude-plugin/`), and
  `quiet-run --help` prints usage instead of running `--help` as a command.

- `make hygiene` rejects worktrees older than 24 hours or beyond the cap of
  three, and omits fresh worktrees within limits. Use short branches in the main
  checkout. Reserve worktrees for colliding concurrent writers and land changes
  the same day. [Rationale](references/trunk-based-agent-worktrees-2026-11.md)

- Work is ranked: keep running systems up, then make failures explain
  themselves, then deliver new results (AGENTS.md step 2). Direct delivery's
  70/30 feature bias now yields to that order. A step-4 sentence duplicating
  kernel item 5 was removed to pay for it.

- Kernel item 7 now asks whether something is needed before how to build it:
  question the requirement, try deletion or reuse, simplify, then optimize,
  naming where any removed ability is preserved. Removed duplicated runtime
  sentences so the default reading stays under budget; rationale in
  `references/necessity-before-method-2026-11.md`.

- Added optional authority-bound task controls, independent claim/scenario
  evidence contracts, native transition gates, scoped capability receipts,
  compare-and-swap reconciliation, feedback closure and semantic WIP admission.
  Required controlled tasks fail closed through the existing project-work route.
- Added selected-state observation, consistent task checkpoints, owned scratch
  preserve/retire/restore and matched control evaluation under owner criteria.
  Native CLI integration runs in `make check`; explicit negative cases cover
  stale authority/evidence, denied capability and unsafe or stale state.
- Indexed all nine research failure families against mechanisms, judgment and
  primary-source provenance. Kept deeper rationale on demand and distinguished
  experimental findings from hypotheses; no productivity gain is claimed.
- Consolidated delivery-feasibility and preserved contribution histories. Kept
  deliberate effort selection and the portable Medium baseline while adding
  early route discovery and next-change responsibility.

- Added scoped delivery claims, necessity checks, observation completeness and
  invalidation, operational-entry proof, bounded recovery and resource-lifecycle
  guidance through existing owners. These outcome procedures remain on demand.
- Made `quiet-run` explicitly process-only; added opt-in hash-bound JSON recall
  coverage and continuation; separated benchmark worker/evaluation/observed-loop
  timing and preserved worktrees containing recoverable state before retirement.
- Added focused mechanism tests, primary-source research rationale and neutral
  behavioral cases. A candidate-only supported-worker release repair passed
  independent consumer acceptance; broad adherence and efficiency gains remain
  unmeasured.

- Made single capability authority explicit across entry points, adapters, jobs, compatibility and fallback paths. Module design and refactoring require native boundary checks that reject deliberate bypasses, alongside independent validation of the authority's coverage and calculations. This guidance does not establish conformance in adopting products.
- Replaced undefined premium/allowlist terminology and the Medium-only ceiling with a dated explicit routing policy: Sol/Medium main coding, Luna/Medium focused workers and Luna/Low routine work; coordinator-justified Luna/High or Sol/Medium/High escalation; no Astra or above-High workers. Added native opt-in Codex defaults, reuse/role-override and no-installation cases, and the hosted Responses API same-model boundary. Treat 80/20 mixes as review heuristics rather than quotas, distinguish API prices from subscription usage, and preserve finite budgets and acceptance. This is an instruction/configuration update, not installed runtime enforcement or measured savings.
- Replaced justified-inheritance exceptions with an explicit fail-closed worker dispatch contract covering launch, fork, resume and follow-up: non-premium model/effort allowlists, bounded context, finite assignment/aggregate budgets, no automatic budget resets and no premium-worker escalation. Updated the skill trigger and operating corpus, documented current native Codex defaults and their enforcement limits, and added proposed behavioral regression cases. Starter ceilings are policy choices, not measured optima; no runtime enforcement or cost saving is claimed.
- Added an instruction-only completion boundary to the operating corpus and adoption templates: continue necessary authorized work before finalizing, repair relevant verification failures, and distinguish checkpoints from completion. Added a single-prompt behavioral regression protocol without claiming measured reliability or introducing runtime infrastructure.
- Made executor routing capability-based so a low-cost coordinator can dispatch a bounded stronger specialist, with explicit launch contracts, live availability checks, de-escalation, and visual/3D acceptance cases.
- Removed personal environment residue from public guidance and references, generalized the local CLI/editor setup, and added recurring whole-corpus privacy review guidance.
- Initial repository foundation.
- Added principles for context economics, local execution, caching, incremental semantic work, collaboration, measurement, evidence, and local overrides.
- Added a focused default agent operating corpus and explicit reading boundary so ordinary agents do not crawl the full documentation/research tree.
- Added a separate `references/` archive preserving external context/instruction research without imposing it on normal runtime context.
- Added instruction/context adherence experiments covering baseline failure, ablation, instruction interference, context pressure, and model/enforcement escalation.
- Added deterministic instruction-footprint inventory tooling and context/adherence metrics.
- Added low-friction quick wins and tightened the global instruction template and efficiency skill to reduce recurring instruction cost.
- Added agent-legible code guidance: semantic locality, explicit contracts/dependencies/state, analyzable control flow, behavior-level tests, mechanically enforced invariants, and anti-patterns that increase future agent context/edit radius.
- Defined agent analyzability as **bounded mental-model construction by a fresh weaker coding model**, rather than formal proof or strongest-model eventual success; added weak-reader semantic accuracy/context-expansion metrics and experiments.
- Added a compact source-scoped `AGENTS.md` router plus four focused source-work skills: new module boundary, new unit inside a module, changing/refactoring a local unit, and refactoring a whole module/boundary.
- Added a skill-granularity experiment to test whether focused-skill context/adherence gains exceed discovery and routing overhead.
- Added code-legibility research spanning batch/punch-card systems, structured programming, information hiding, JPL/NASA, airborne/real-time assurance, repository-level LLM retrieval, SemBench/LongCodeU/CodeGlance/CodeSense, and agent-first engineering.
- Added agent-efficient runtime diagnostic guidance based on progressive disclosure: compact outcome/capsule first, correlated focused evidence next, retained raw artifacts last.
- Added offline postmortem bundles so crashes remain diagnosable after the target process is dead: a small manifest indexes progressively deeper stack/event/environment/trace/dump/log artifacts.
- Added bounded flight-recorder, deterministic record/replay, persistent crash-buffer and dynamic targeted-probe escalation guidance for hard incidents.
- Added focused skills for producing runtime feedback and consuming failure evidence, plus a diagnostic-feedback experiment covering dead targets, environmental failures, duplicate storms, CI/build failures, partial telemetry and self-healing attempts.
- Updated `quiet-run` to emit a structured layered diagnostic bundle instead of automatically pasting a fixed failure tail into agent context.
- Preserved diagnostic-feedback research covering Deep Space 1 beacon/fault protection, syslog, minidumps/crash reports, Java Flight Recorder, supervision/crash-only/autonomic systems, delta debugging, deterministic replay, Dapper/SRE/OpenTelemetry, Kubernetes, structured build/static-analysis protocols, and modern LLM-facing observability.
