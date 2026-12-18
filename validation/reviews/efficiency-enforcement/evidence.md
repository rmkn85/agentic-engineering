# Evidence

Observed workflow failures across multi-agent development sessions:
1. Agents repeatedly probed `.venv`, `which`, `ls`, and directories from shell instead of using repository entrypoints or a Turn-0 runtime card.
2. Agents ran raw `rg` and `find` over source code and SQL DDL rather than reading manifests or using a deterministic AST/symbol/DDL index.
3. Noisy test suites, multi-line JSON tool probes (`ffprobe` / compiler banners), and shell output were streamed into conversation context instead of running via `quiet-run` with compact 1-line verdicts and scratch logs.
4. Agents manually polled background commands (`sleep`, status loops, `tail`) instead of relying on reactive completion notifications.
5. Agents wrote monolithic functions exceeding repository complexity caps and entered multi-turn lint-fix trial-and-error loops because single-file static checks did not fire immediately after writes/edits.
6. Hook failures and repeated guard blocks risked either silent pass-through or infinite workaround loops instead of surfacing explicit incident records and halting to report to the user/coordinator.
