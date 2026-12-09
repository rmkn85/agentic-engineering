---
name: supply-chain-guard
description: Vet dependencies, inspect external source, or edit CI and containers.
---

# Supply-chain guard

## Dependencies and tools

- Confirm the exact package name and publisher in the official registry. Match the listed maintainer repository and release to the intended upstream.
- Check the release age, review the exact version's npm lifecycle scripts and direct and transitive lock changes, and inspect Python wheels for `.pth` and native code before installing. Use reviewed locks and the configured release cooldown.
- Pin external CLI, MCP, and action versions. Verify upstream checksums, signatures, or commit identities before execution. Require a reviewed version-specific exception for necessary native install steps.

## Inspect without executing

- Fetch the specific version into an agent-owned temporary directory outside the workspace. Use an empty home without inherited credentials. Inspect metadata and bytes in a network-disabled, read-only environment.
- List archive members before inspection. Open individual regular files through the archive reader. Reject absolute paths, parent traversal, link entries, duplicate members, unexpected file types, and unreasonable sizes before any extraction.
- Clone without checkout or submodules, with Git system and global config disabled, credential helpers cleared, hooks disabled, and fsmonitor disabled. Use Git object readers or an isolated read-only projection. Exclude author-provided agent, IDE, MCP, and environment configs from that projection.
- Read files as data. Keep IDEs, package lifecycle steps, repo hooks, and build scripts inactive. When safe inspection itself requires Python, use a trusted interpreter with `-I -S`.

## CI and credentials

- Keep tokens out of prompts, shell arguments, build environments, and logs. Check variable names and deny paths with harmless canaries. Keep build and test execution away from deploy credentials and give the publishing step only the scoped credential it needs.
- Run the repository's lock and workflow checks, including `zizmor`. Preserve the pinned tools, script blocks, cooldown, and read-only checkout authentication.
