---
alwaysApply: false
trigger: glob
globs: "**/package.json, **/package-lock.json, **/.npmrc, **/pnpm-*.yaml, **/yarn.lock, **/pyproject.toml, **/uv.toml, **/uv.lock, **/requirements*.txt, **/pixi.toml, **/environment.yml, **/Cargo.toml, **/Cargo.lock, **/go.mod, **/go.sum, **/Dockerfile*, **/.github/workflows/**, **/*mcp*.json"
paths:
  - "**/package.json"
  - "**/package-lock.json"
  - "**/.npmrc"
  - "**/pnpm-*.yaml"
  - "**/yarn.lock"
  - "**/pyproject.toml"
  - "**/uv.toml"
  - "**/uv.lock"
  - "**/requirements*.txt"
  - "**/pixi.toml"
  - "**/environment.yml"
  - "**/Cargo.toml"
  - "**/Cargo.lock"
  - "**/go.mod"
  - "**/go.sum"
  - "**/Dockerfile*"
  - "**/.github/workflows/**"
  - "**/*mcp*.json"
---

Load `.agents/skills/supply-chain-guard/SKILL.md`. Confirm dependency identities in the official registry. Preserve the seven-day cooldown, locks, and script blocks. Pin external actions by commit, images by digest, and MCP servers by reviewed version and integrity.
