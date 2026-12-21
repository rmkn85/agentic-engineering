---
name: efficient-execution
description: Use for any repository engineering task — building, changing, debugging, or refactoring — to reach the same outcome with fewer reads, less context output, fewer reruns, and fewer retries.
---

# Efficient execution

Goal: the same outcome and quality bar with less model work, wall time, and rework. `AE` is the agentic-engineering checkout holding this skill (`../..`).

1. **Pin the outcome and its proof.** State what must hold and the cheapest proving check before editing. Keep scope, user priorities, permissions, source coverage, and acceptance. Select from the remaining outcome gap; a ready task or proposed solution is not its own priority or necessity proof. For integrated work follow [direct delivery](../../docs/execution/direct-delivery.md).
2. **Test feasibility first.** Run the single command or lookup that could invalidate the plan (build, API, access) before dependent preparation.
3. **Locate, then read.** Search by name, symbol, or history to find relevant lines. Read those ranges, not whole files or trees. Do not re-read unchanged inputs or files you just wrote.
4. **Give mechanical work to tools.** Use formatters, compilers, linters, codemods, or scripts to rename, count, compare, or transform. Run stable documented commands without reading their implementation unless they fail.
5. **Keep output out of context.** Run builds and tests via `AE/tools/quiet-run -- <command>`: one line on success, an excerpt path on failure, full log on disk. Query logs with `AE/tools/observation-recall.py` instead of rerunning. See [observation economy](../../docs/execution/observation-economy.md).
6. **Batch independent steps.** Issue independent searches, reads, and checks together. Edit each file in one pass where possible.
7. **Validate narrowly, then broadly once.** Run focused unit checks while iterating and the full suite once at integration. Reuse passing results until inputs change. Prove one representative case before multiplying a pattern.
8. **Diagnose before retrying.** Read the error and change the hypothesis after a failure. Stop unchanged structural or permission retries; follow [bounded recovery](../../docs/execution/bounded-recovery.md).
9. **Delegate only for concrete gain**: long/noisy operations, independent parallel work, or fresh judgment. Keep tightly coupled judgment local. Load [orchestrating-workers](../orchestrating-workers/SKILL.md) before choosing a worker, model, effort, or spending level.
10. **Finish the outcome.** Run the proving check. Missing checks stay open; report them. Complete executable work now instead of listing next steps. In long work, use [steering-delivery](../steering-delivery/SKILL.md) at checkpoints.
11. **Close the broken-tool feedback loop.** If a wrapper, hook, or code index fails on your OS, omits key failure output, or misses visible or newly written code, never work around it silently. Log via `AE/tools/tool_feedback.py report --repo . --tool <name> --symptom <kind> --detail "..."` (surfaces on `Stop`/`SessionStart`), fix in `AE` with a regression test when editable and in scope, or report explicitly.

Code changes: load the matching skill from the [skills index](../README.md).

## When the repository uses the work audit

Run `python3 AE/tools/work_audit.py --root <repository>` and do its FOCUS line now; "the next task" includes closing blocking records tasks in one short commit first. Only a request naming another task overrides it. When editing a flagged area (tasks, handoff, instructions), leave it within limits in that commit. Deduplicating instructions changes no rule and needs no owner decision; changing a rule does. Verify findings first; if wrong, add `{"kind", "path", "reason"}` to `ignore` in `.agent/audit.json` in the same commit. The audit flags records loops, repeated steps, unfinished code, and handoff bloat. Progress is changed behaviour proven by a check.
