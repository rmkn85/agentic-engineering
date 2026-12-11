# Start and migrate with engineering standards

Use this procedure when a project first adopts the [specification contract](../specifications/README.md), when approved guidance changes, or when an active task reveals a relevant gap. Preserve the [newcomer contract](newcomer-contract.md), local authority and the assigned product outcome. This is an incremental adoption route, not permission for a repository-wide rewrite.

## When to adopt or migrate

| Situation | Action now | Work that does not follow automatically |
| --- | --- | --- |
| New project or new component | Select the relevant profile, state the first useful contract, choose native checks and build one verified vertical slice | A compliance platform, every standard or a large specification before useful work |
| Active task with unfinished changes | Checkpoint owned work, read the approved update and reassess the affected contract before the next relevant write | Discarding work, switching branches or restarting the entire project |
| Existing component being changed | Compare its actual behavior/constraints to the new obligations; characterize relevant legacy behavior and close in-scope gaps | Reformatting or redesigning unrelated modules |
| Known material safety, security, data-integrity or accessibility violation | Prevent the dependent harmful action; repair in scope or escalate the exact unresolved risk through its owner | Hiding an immediate problem in an indefinite migration backlog |
| Stable untouched legacy area | Preserve behavior; record only material known debt with an owner and review trigger | A big-bang conversion or inventing defects without evidence |
| New standard edition or changed guidance | Review applicability and semantic differences through the project's normal update route | Automatic adoption, altered legal claims or fetching every upstream source on every task |
| Formal assurance required by product or contract | Obtain the required edition, expertise and evidence before the relevant acceptance/delivery claim | Self-certifying from a summary or substituting a convenient newer edition |

A request to adopt newer engineering guidance authorizes the bounded guidance integration, not unrelated product changes or a waiver of stronger local requirements. Ordinary in-scope fixes need no additional approval. Separate conflicting product decisions from implementation choices the agent is already authorized to make.

## New work

Read the local entry and approved profile. Identify purpose, consumers, trust boundaries, state/effects and the existing delivery route. Use [precise technical language](../specifications/technical-language.md) and the smallest adequate requirement/mechanism/check record (an issue or test suffices for small tasks).

Reuse native components, formatter, type checker, tests, CI and diagnostics; add only checks protecting real obligations. Establish expected behavior and consequential failure/boundary cases before coding. For fresh projects or components, declare the configuration-driven ownership boundary upfront with one native rejecting example in the normal check command, and require every authored change to name: (1) owner, (2) editable source, (3) admission path, (4) ordinary consumer, and (5) independent rejecting proof before completion. Lock cross-boundary contracts upfront, run single-pass gate checks, and keep commits per-component owner. Ship a validated slice rather than documentation volume, resolving uncertainty via the [specification contract](../specifications/README.md#resolve-uncertainty-without-inventing-requirements).

## Existing and active work

### 1. Preserve identity and owned work

Start first adoption with the [read-only lifecycle inventory](newcomer-contract.md#lifecycle-entry-by-repository-state): tracked source, declared consumers (empty means unknown coverage), dirty/active/pinned resources and cleanup preview. Preserve tracked content and unfinished work; retire only through the owner's maintained producer after retention review. Bind fresh small repositories directly to source and verification without unused scaffolds.

Record current task, source revision, dirty state, active checks and next action in the continuation record. Preserve unrelated edits, coordinate concurrent writers, and use authorized checkpoints without committing others' work or sensitive files, or resetting, cleaning, force-pushing or switching branches.

Read the approved upstream revision via an authorized checkout or connector and pin that exact commit ("latest" resolves once now, never a moving target). Keep stricter local/product rules and reconcile contradictions explicitly.

### 2. Compare three sources

Compare prior adopted guidance, newly reviewed guidance and local adaptations; if prior provenance is unknown, state that and use current local instructions as baseline without overwriting adaptations.

Compare desired behavior against current code and tests on affected paths. On first adoption of configuration-driven ownership, inventory embedded constants, identity checks and inline rules, migrating confirmed authored choices through an ordinary consumer. Characterization tests record observed behavior without making bugs authoritative; preserve accepted compatibility and distinguish new requirements from wording clarifications.

### 3. Classify and bound the delta

Use the existing task/provenance record rather than a new mandatory tracker. Retain only decision-bearing fields:

```text
Source: prior adopted revision (or unknown) -> reviewed upstream commit
Scope: affected local instructions, components, consumers and work in progress
Profile: applicable standards/editions and any local terminology convention
Delta: wording-only | equivalent mechanism | behavior change | assurance gap
Evidence: current checks and their limits; evidence invalidated by this delta
Disposition: adopted | already equivalent | deferred | blocked | not applicable
Remaining gap: consequence, owner, mitigation and concrete review/retry trigger
```

Not applicable needs a real scope reason. Deferred requires a bounded reason and review trigger; it cannot excuse a new in-scope violation or known immediate harm. Already equivalent requires evidence of equivalent behavior and delivery, not a matching file name. Adopted identifies the guidance integration; verified product properties require their separate results.

### 4. Migrate in coherent increments

Separate semantic-preserving language changes from behavioral changes. Preserve actors, obligation strength, conditions, units, exceptions, identifiers and protected state. Do not rename public fields, alter accepted thresholds or tighten client preconditions as a prose cleanup.

For a behavior change, update the authoritative requirement, preserving mechanism and dependent tests together. Test the old and new consumer boundaries where compatibility matters. Data/schema changes need an authorized plan for old/new versions, interrupted execution and data preservation. Rehearse recovery on suitable non-production fixtures; do not claim rollback can reverse an irreversible external effect. A missing restore or authorization prerequisite blocks that effect, not unrelated work.

Enable new mechanical checks using the project's normal commands. A scoped existing-debt baseline may prevent new violations while known unrelated debt is resolved, but must retain scope, owner and exit trigger. Do not disable checks, raise thresholds or suppress failures merely to make migration green. Retire superseded duplicate guidance only after the replacement routes and required resources are verified.

### 5. Deliver instructions to the actual agents

Updating a file does not reload a running host or worker. Explicitly read the revised local entry in the active session. Pass the affected contract and revision to active workers before their next relevant write. Confirm which revision each relevant context received; receipt is not evidence of behavioral adherence. Source-only checks, matching copies and acknowledged updates do not establish adoption. Exercise the affected active worker through its actual normal entry and instruction stack on a representative decision; retain the exact received revision and observed behavior. An extra reminder supplied only for the trial must not masquerade as ordinary-stack proof.

Where the host cannot refresh a context, checkpoint and restart only the affected work at a supported safe boundary. Preserve completed work and reconcile outputs produced under the prior contract. Do not invent a reload command or assume every host inherits the same files. Keep the changes in the local approved instruction route so future sessions receive them without this chat.

### 6. Verify and continue the original task

Run focused checks on the changed contract and broader acceptance at the existing integration boundary. Validate an ordinary representative task with no extra standards reminder when possible. Keep human/assistive-technology, real-host and independent-agent checks explicitly open when they have not run. Use the [behavioral probes](../../experiments/specification-integrity.md) for adoption evaluation, not as a new product backlog.

Record source revision, local mapping/adaptations, actual results and remaining gaps. Resume the original product task in the same authorized run when unblocked. A standards update is not a reason to stop at a documentation report, nor to claim all legacy areas were migrated.

## Maintenance and rollback

Review touched source and consumer drift with the scoped native checks selected at adoption. During ongoing maintenance, recheck affected producers, readers, schemas, and AST/dependency guards before completion. Reuse evidence until its relevant inputs change; broaden at the existing integration boundary.

Review the profile when affected behavior changes, an incident exposes a gap, required tooling/standards change, or the owner requests an upgrade. Reuse valid checks and stable local copies between those triggers. Do not fail a build merely because upstream released another commit.

If an adoption mechanism causes regressions, revert or repair that coherent change through the normal source-control route while preserving evidence and local edits. Reverting an instruction file does not remove safety obligations or undo product data changes. Report the remaining contract and risk explicitly.

## Active-agent handoff

Use this compact prompt, substituting the reviewed revision when known:

```text
Adopt the reviewed update from rmkn85/agentic-engineering.
Read its AGENTS.md, docs/agent-corpus/README.md and
 docs/adoption/standards-migration.md. Resolve and record the upstream commit.
Preserve current work and stronger local rules. Apply the relevant language,
requirements, implementation, evidence and accessibility contracts to your
active task; migrate incrementally, not by a blanket rewrite. Refresh the
local instructions and affected worker contexts. Run the project's native
checks, report remaining gaps honestly, then continue the original task.
```

The source repository can make this route available; only a real host/project trial can show that another running agent received and applied it. Do not claim a cross-project rollout from an upstream commit alone.
