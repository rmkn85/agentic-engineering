---
name: efficient-execution
description: Use when picking up any engineering task in a repository - building, changing, debugging or refactoring - to reach the same outcome with fewer reads, less output in context, fewer reruns and fewer retries.
---

# Efficient execution

Goal: the same outcome and quality bar, with less model work, wall time and rework. `AE` is the agentic-engineering checkout that holds this skill (`../..` from this file).

1. **Pin the outcome and its proof.** State what must be true and the cheapest check that proves it before you edit. Keep scope, explicit user priorities, permissions, source coverage and acceptance. Select from the actual remaining outcome gap; a ready task or proposed solution is not its own priority or proof of necessity. For integrated work follow [direct delivery](../../docs/execution/direct-delivery.md).
2. **Test feasibility first.** Run the one command or lookup that could invalidate the plan (the build runs, the API exists, access works) before any preparation that depends on it.
3. **Locate, then read.** Search by name, symbol or history to find the few places that matter. Read those ranges, not whole files or trees. Do not re-read a file you just wrote or an input that has not changed.
4. **Give mechanical work to tools.** Use the formatter, compiler, linter, codemod or a script to rename, count, compare or transform. Run a stable documented command without reading its implementation unless it fails.
5. **Keep output out of context.** Run builds and tests through `AE/tools/quiet-run -- <command>`: one line on success, an excerpt path on failure, the full log on disk. Query that log with `AE/tools/observation-recall.py` instead of rerunning the command. See [observation economy](../../docs/execution/observation-economy.md).
6. **Batch independent steps.** Issue independent searches, reads and checks together. Make one edit pass per file where you can.
7. **Validate narrowly, then broadly once.** Run the focused check for the changed unit while iterating and the full suite once at integration. Reuse a passing result until one of its inputs changes. Prove one representative result before you multiply a pattern.
8. **Diagnose before you retry.** After a failure, read the error and change the hypothesis. Stop unchanged structural or permission retries; follow [bounded recovery](../../docs/execution/bounded-recovery.md).
9. **Delegate only for a concrete gain**: a long or noisy operation, independent parallel progress, or fresh judgment. Keep tightly coupled judgment local. Load [orchestrating-workers](../orchestrating-workers/SKILL.md) before you choose a worker, model, effort or spending level.
10. **Finish the outcome.** Run the proving check. Missing checks remain open; report them. Do executable required work now instead of listing it as next steps. In long work, use [steering-delivery](../steering-delivery/SKILL.md) at checkpoints.
11. **Never overlook broken tools — close the feedback loop.** If a wrapper, hook, or code index fails on your OS (macOS/Windows/Linux), omits key failure output, or misses code you just wrote or already saw in context, do not work around it silently. Log it via `AE/tools/tool_feedback.py report --repo . --tool <name> --symptom <kind> --detail "..."` (which surfaces on `Stop`/`SessionStart`), fix it in `AE` with a regression test when editable and in scope, or report it explicitly to the user.

Code changes: load the matching skill from the [skills index](../README.md) for the shape of the change.

## When the repository uses the work audit

Run `python3 AE/tools/work_audit.py --root <repository>` and do its FOCUS line in this session. A request for "the next task" includes it: close any records task that blocks it in one short commit, then continue. Only a request that names a different task overrides it. When your work writes to an area the audit flags (task list, handoff, instructions), leave that area within its limits in the same commit. Moving duplicated instructions into one source changes no rule and needs no owner decision; changing what a rule says does. Check a finding before acting on it; if it is wrong, add `{"kind", "path", "reason"}` to `ignore` in `.agent/audit.json` in the same commit so no later agent is sent there. The audit reads the repository's history: records-only loops, repeated steps, unfinished code, handoff bloat. Progress is changed behaviour that a check proves.
