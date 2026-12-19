.DEFAULT_GOAL := help
.PHONY: help check control-trial contributor-trial external-report external-smoke guidance-budget guidance-delta finish-check hygiene prove findings review-check audit-self toolchain-doctor toolchain-prepare toolchain-smoke
help:
	@printf '%s\n' 'Read AGENTS.md for scope and privacy.' 'make check: offline contributor regressions and native control integration; Python 3.12+ and Git.' 'make finish-check: refuse to finish while .agent/goal.json is unmet.' 'make findings: fail while any review finding in validation/findings.jsonl is open.' 'make prove: disable each rule in validation/mutations in a disposable copy and require its tests to fail.' 'make hygiene: fail on merged-but-kept branches, worktrees over a day old or more than three, dated plan/handoff trees or tracked scratch.' 'make audit-self: fail when the change since BASE is a records loop or mostly records/process by added lines.' 'make guidance-delta: fail when runtime prose grows since BASE (default origin/main) without a mechanism.' 'make control-trial: exercise outcome, runtime, recovery and evaluation command routes.' 'make contributor-trial: run make check from cold/stale disposable clones of committed HEAD.' 'make external-report: show instrumented external-practice use in this checkout.' 'make external-smoke: network-enabled pinned-upstream fixture; installs into a private cache.'
check:
	@python3 -m unittest discover -s tools/tests -v
	@python3 tools/check-outcome-controls.py
	@python3 tools/check_guidance_budget.py
	@python3 tools/check_findings.py --integration
control-trial:
	@python3 tools/check-outcome-controls.py
guidance-budget:
	@python3 tools/check_guidance_budget.py
guidance-delta:
	@python3 tools/check_guidance_budget.py --base $(or $(BASE),origin/main)
finish-check:
	@python3 tools/finish_check.py
findings:
	@python3 tools/check_findings.py --strict
audit-self:
	@python3 tools/work_audit.py --since $(or $(BASE),origin/main) --fail-on loop,records-heavy
review-check:
	@python3 tools/check_review.py --base $(or $(BASE),origin/main)
prove:
	@python3 tools/prove_guards.py
hygiene:
	@python3 tools/check_hygiene.py --strict $(if $(BASE),--base $(BASE),)
contributor-trial:
	@python3 tools/check-fresh.py --entry README.md --route-source tools/check-fresh.py --timeout 240 -- make check
external-report:
	@python3 tools/external_practices.py report
external-smoke:
	@python3 tools/check-external-practices.py

.PHONY: context7-cache-plan context7-cache-apply
context7-cache-plan:
	@./tools/make context7-cache-plan SPEC_FILE=$(SPEC_FILE)
context7-cache-apply:
	@./tools/make context7-cache-apply PLAN_SHA256=$(PLAN_SHA256)

.PHONY: context7-cache-probe
context7-cache-probe:
	@./tools/make context7-cache-probe CONFIG_SHA256=$(CONFIG_SHA256)

.PHONY: adoption-inventory
adoption-inventory:
	@python3 tools/lifecycle_inventory.py

toolchain-doctor:
	@python3 tools/toolchain.py doctor

toolchain-prepare:
	@python3 tools/toolchain.py prepare

toolchain-smoke:
	@python3 tools/toolchain.py prepare
	@python3 tools/toolchain.py doctor
	@python3 -c 'import json, pathlib, subprocess, sys; info = json.loads(subprocess.check_output([sys.executable, "tools/toolchain.py", "doctor", "--json"], text=True)); b = pathlib.Path(info["bin_dir"]); [subprocess.run([str(b / t), "--version"], check=True) for t in ("uv", "rg", "jq", "ae-jq", "duckdb", "ast-grep", "ruff")]; res = subprocess.check_output([str(b / "ae-jq"), ".s"], input=json.dumps({"s": {"a": {"x": 0.123456}, "b": {"x": 2}}}), text=True); assert res == "key\tx\na\t0.1235\nb\t2\n", repr(res); subprocess.run([str(b / "ae-python"), "tools/symbol_index.py", "build", "--repo", "."], check=True); doc = subprocess.check_output(["./tools/ae-graph", "doctor", "--repo", "."], text=True); assert doc.startswith("SCOPE "), repr(doc); mp = subprocess.check_output(["./tools/ae-graph", "map", "--repo", "."], text=True); assert mp.startswith("SCOPE ") and len(mp.splitlines()) >= 2, repr(mp); subprocess.run([str(b / "ae-python"), "-m", "unittest", "tools.tests.test_ae_graph", "tools.tests.test_symbol_index"], check=True)'
