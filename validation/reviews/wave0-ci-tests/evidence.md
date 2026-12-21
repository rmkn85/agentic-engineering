# Evidence

Baseline checks on `agentic-engineering` failed on five existing tests (`test_skills.py:41` word count 672 > 600, `test_skills.py:95` picking `telemetry.jsonl` instead of the bundle directory, and three loopback HTTP tests in `test_project_work.py` routing `127.0.0.1` through `http_proxy` for HTTP 400). Sequential `unittest discover -s tools/tests` took 136.58 s across 62 modules, and all three `.github/workflows/*.yml` jobs still targeted `ubuntu-latest` (with `supply-chain.yml` invoking GitHub-hosted `step-security/harden-runner`).
