# Independent Gate 2 Review: `agentic-engineering` (`W0-M3`)

Accepted for `W0-M3` (`Makefile`, `.github/workflows/verify.yml`, `.github/workflows/supply-chain.yml`, `.github/workflows/external-practices.yml`).

All three workflows run exclusively on `[self-hosted, romik-desktop, general]` with zero GitHub-hosted runner labels (`ubuntu-*`, `macos-*`, `windows-*`) or `step-security/harden-runner`. `supply-chain.yml` preserves SHA-pinned `actions/checkout` (`11d5960a326750d5838078e36cf38b85af677262`), `permissions: contents: read`, `persist-credentials: false`, and SHA-256-verified offline `zizmor` (`v1.33.1`) execution inside a trapped `mktemp -d` directory.

`Makefile` (`check:`) delegates test execution to `tools/run_tests.py`, which runs all 62 `tools/tests/test_*.py` modules across a bounded `ThreadPoolExecutor` (`min(4, os.cpu_count() or 2)` default or `AE_TEST_WORKERS`) with isolated per-module `TemporaryDirectory` (`TMPDIR`/`TEMP`/`TMP`) cleaned on exit or timeout. `tools/run_tests.py` executed all 721/721 tests (matching `unittest.defaultTestLoader.discover` count 721) in 42.05s (`workers=4`), and `tools/make check-quiet REPO=agentic-engineering`, `tools/make hygiene REPO=agentic-engineering`, `make guidance-delta`, and `make audit-self` all passed with zero leaked temporary directories or weakened checks.
