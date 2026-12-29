import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOL = Path(__file__).resolve().parents[1] / "agent_hooks.py"
spec = importlib.util.spec_from_file_location("agent_hooks", TOOL)
hooks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hooks)


class AgentHooksTests(unittest.TestCase):
    def result(self, value, code=0):
        return subprocess.CompletedProcess([], code, json.dumps(value) if value is not None else "", "")

    def test_stop_normalizes_empty_success_for_codex(self):
        with patch.object(hooks, "invoke", return_value=self.result(None)):
            self.assertEqual(hooks.stop(Path("."), {}), {"continue": True})

    def test_stop_preserves_block_and_reason(self):
        response = {"decision": "block", "reason": "Consumer has not passed"}
        with patch.object(hooks, "invoke", return_value=self.result(response)):
            self.assertEqual(hooks.stop(Path("."), {}), response)

    def test_start_records_repetition_without_rerunning_acceptance(self):
        calls = []
        def invoke(name, root, *args, **kwargs):
            calls.append((name, args))
            return self.result({"focus": "Repair the consumer", "findings": [{"kind": "loop"}]})
        with tempfile.TemporaryDirectory() as temp, patch.object(hooks, "invoke", side_effect=invoke):
            result = hooks.start(Path(temp))
        self.assertIn("Repair the consumer", result["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(calls, [("work_audit.py", ("--json",)),
                                 ("finish_check.py", ("--trigger", "repetition"))])

    def test_start_inspects_stale_receipt_without_running_checks(self):
        calls = []
        def invoke(name, root, *args, **kwargs):
            calls.append((name, args))
            return self.result({"state": "stale"} if "--inspect" in args else {"focus": "Review goal"})
        with tempfile.TemporaryDirectory() as temp, patch.object(hooks, "invoke", side_effect=invoke):
            root = Path(temp)
            (root / ".agent").mkdir()
            for name in ("goal.json", "goal-status.json"):
                (root / ".agent" / name).write_text("{}")
            hooks.start(root)
        self.assertIn(("finish_check.py", ("--trigger", "stale-evidence")), calls)
        self.assertTrue(all("--hook" not in args for _, args in calls))

    def test_adapter_failure_ends_unverified_not_accepted(self):
        result = subprocess.run([sys.executable, str(TOOL), "--host", "codex", "--event", "stop"],
                                input="[]", text=True, capture_output=True)
        response = json.loads(result.stdout)
        self.assertFalse(response["continue"])
        self.assertIn("NOT verified", response["systemMessage"])

    def test_native_configs_use_same_adapter(self):
        root = TOOL.parents[1]
        codex = json.loads((root / ".codex/hooks.json").read_text())["hooks"]
        for event in ("SessionStart", "Stop"):
            self.assertIn("tools/agent_hooks.py", codex[event][0]["hooks"][0]["command"])

    def test_real_adapters_from_nested_cwd_keep_start_read_only_and_stop_outcome_bound(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            (root / 'nested').mkdir()
            (root / 'tools').symlink_to(TOOL.parent, target_is_directory=True)
            (root / '.gitignore').write_text('.agent/\n__pycache__/\n')
            (root / 'requirements').write_text('The consumer reads a working result')
            (root / 'source').write_text('working')
            (root / 'verify.py').write_text("from pathlib import Path\np=Path('.agent/count')\n"
                                           "p.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
                                           "assert Path('source').read_text() == 'working'\n")
            (root / 'Makefile').write_text('consumer-check:\n\t@python3 verify.py\n')
            (root / '.agent').mkdir()
            goal = {'goal': 'Consumer reads working result', 'requirement_refs': ['requirements'],
                    'acceptance': [{'id': 'consumer', 'check': 'Consumer works', 'run': 'consumer-check'}]}
            def save():
                (root / '.agent/goal.json').write_text(json.dumps(goal))
            save()
            config = json.loads((TOOL.parents[1] / '.codex/hooks.json').read_text())['hooks']
            def invoke(event):
                # This exercises maintained commands with real subprocesses; it is
                # deliberately not a claim that a native host discovered the config.
                command = config[event][0]['hooks'][0]['command']
                result = subprocess.run(command, shell=True, cwd=root / 'nested', text=True,
                                        input=json.dumps({'cwd': str(root / 'nested'), 'session_id': 'fixture'}),
                                        capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)
            self.assertEqual(invoke('Stop'), {'continue': True})
            self.assertFalse((root / '.agent/reflection-state.json').exists())
            (root / 'source').write_text('regressed')
            count = (root / '.agent/count').read_text()
            start = invoke('SessionStart')
            self.assertIn('stale-evidence', start['hookSpecificOutput']['additionalContext'])
            self.assertEqual((root / '.agent/count').read_text(), count)
            self.assertEqual(invoke('Stop')['decision'], 'block')
            self.assertFalse(json.loads((root / '.agent/goal-status.json').read_text())['met'])
            (root / 'source').write_text('working')
            goal['reflection'] = {'interventions': [{'observation': 'The source had regressed after handoff',
                  'evidence': 'requirements', 'hypothesis': 'Restoring source repairs the consumer',
                  'expected_effect': 'The consumer will read working result', 'run': 'consumer-check'}]}
            save()
            self.assertEqual(invoke('Stop'), {'continue': True})
            self.assertTrue(json.loads((root / '.agent/goal-status.json').read_text())['met'])

    def test_efficiency_hooks_across_antigravity_claude_and_cursor(self):
        def run_cli(host, event, payload, root):
            return subprocess.run(
                [sys.executable, str(TOOL), "--host", host, "--event", event, "--root", str(root)],
                input=json.dumps(payload), capture_output=True, text=True, check=False, timeout=30,
            )

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / ".gitignore").write_text(".agent/\n.agent-cache/\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", ".gitignore"], check=True)
            subprocess.run(
                ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t",
                 "commit", "-qm", "init"],
                check=True,
            )
            bad_py = root / "bad.py"
            bad_py.write_text("def broken(:\n", encoding="utf-8")

            # Antigravity: start injects RUNTIME_CARD, pre-tool allows/denies, post-edit -> pre-invoke, stop surfaces incidents.
            ag_start = run_cli("antigravity", "start", {"cwd": str(root)}, root)
            self.assertEqual(ag_start.returncode, 0, ag_start.stderr)
            ag_ctx = json.loads(ag_start.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("RUNTIME_CARD", ag_ctx)

            ag_ok = run_cli("antigravity", "pre-tool", {
                "conversationId": "s1",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git status -sb"}},
            }, root)
            self.assertEqual(ag_ok.returncode, 0)
            self.assertEqual(json.loads(ag_ok.stdout), {"decision": "allow"})

            ag_bad = run_cli("antigravity", "pre-tool", {
                "conversationId": "s1",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest"}},
            }, root)
            self.assertEqual(ag_bad.returncode, 0)
            self.assertEqual(json.loads(ag_bad.stdout)["decision"], "deny")

            ag_post = run_cli("antigravity", "post-edit", {
                "conversationId": "s1",
                "toolCall": {"name": "write_file", "args": {"Path": str(bad_py)}},
            }, root)
            self.assertEqual(ag_post.returncode, 0)
            self.assertEqual(json.loads(ag_post.stdout), {})
            self.assertTrue((root / ".agent-cache/pending-lint.txt").is_file())

            ag_inv = run_cli("antigravity", "pre-invoke", {"conversationId": "s1"}, root)
            self.assertEqual(ag_inv.returncode, 0)
            inv_msg = json.loads(ag_inv.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("POST_EDIT_LINT", inv_msg)
            self.assertFalse((root / ".agent-cache/pending-lint.txt").exists())

            # Claude: pre-tool exit 2 + stderr on deny, post-edit additionalContext.
            cl_bad = run_cli("claude", "pre-tool", {
                "session_id": "s2", "tool_name": "Bash", "tool_input": {"command": "which python3"},
            }, root)
            self.assertEqual(cl_bad.returncode, 2)
            self.assertIn("efficiency-guard", cl_bad.stderr)

            cl_post = run_cli("claude", "post-edit", {
                "session_id": "s2", "tool_name": "Write", "tool_input": {"file_path": str(bad_py)},
            }, root)
            self.assertEqual(cl_post.returncode, 0)
            self.assertIn("POST_EDIT_LINT", json.loads(cl_post.stdout)["hookSpecificOutput"]["additionalContext"])

            # Antigravity Stop surfaces recorded hook-incidents even when repo is clean.
            bad_py.unlink()
            (root / ".agent-cache").mkdir(exist_ok=True)
            (root / ".agent-cache/hook-incidents.jsonl").write_text(
                json.dumps({"kind": "linter_error", "tool": "ruff", "detail": "boom", "session": "s1"}) + "\n",
                encoding="utf-8",
            )
            ag_stop = run_cli("antigravity", "stop", {"conversationId": "s1"}, root)
            self.assertEqual(ag_stop.returncode, 0)
            stop_json = json.loads(ag_stop.stdout)
            self.assertEqual(stop_json["decision"], "continue")
            self.assertIn("HOOK_INCIDENTS", stop_json["reason"])

            # Repeating stop without continuationActive must exit cleanly (no infinite loop).
            ag_stop_repeat = run_cli("antigravity", "stop", {"conversationId": "s1"}, root)
            self.assertEqual(ag_stop_repeat.returncode, 0)
            self.assertEqual(json.loads(ag_stop_repeat.stdout), {})

            # A new incident re-triggers continuation once, then exits cleanly again.
            with (root / ".agent-cache/hook-incidents.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"kind": "hook_error", "tool": "guard", "detail": "boom2", "session": "s1"}) + "\n")
            ag_stop_new = run_cli("antigravity", "stop", {"conversationId": "s1"}, root)
            self.assertEqual(ag_stop_new.returncode, 0)
            new_json = json.loads(ag_stop_new.stdout)
            self.assertEqual(new_json["decision"], "continue")
            self.assertIn("HOOK_INCIDENTS (2)", new_json["reason"])

            ag_stop_done = run_cli("antigravity", "stop", {"conversationId": "s1"}, root)
            self.assertEqual(ag_stop_done.returncode, 0)
            self.assertEqual(json.loads(ag_stop_done.stdout), {})

            # Cursor: beforeShellExecution allow and deny.
            cu_ok = run_cli("cursor", "pre-tool", {"command": "ae-jq .foo data.json"}, root)
            self.assertEqual(cu_ok.returncode, 0)
            self.assertEqual(json.loads(cu_ok.stdout), {"permission": "allow"})

            cu_jqc = run_cli("cursor", "pre-tool", {"command": "jq -c .foo data.json"}, root)
            self.assertEqual(cu_jqc.returncode, 0)
            self.assertEqual(json.loads(cu_jqc.stdout), {"permission": "allow"})

            cu_jq_bad = run_cli("cursor", "pre-tool", {"command": "jq .foo data.json"}, root)
            self.assertEqual(cu_jq_bad.returncode, 0)
            self.assertEqual(json.loads(cu_jq_bad.stdout)["permission"], "deny")

            cu_bad = run_cli("cursor", "pre-tool", {"command": "pytest -q"}, root)
            self.assertEqual(cu_bad.returncode, 0)
            self.assertEqual(json.loads(cu_bad.stdout)["permission"], "deny")

            cu_start = run_cli("cursor", "start", {"cwd": str(root)}, root)
            self.assertEqual(cu_start.returncode, 0, cu_start.stderr)
            self.assertIn("RUNTIME_CARD", json.loads(cu_start.stdout)["additionalContext"])

            cx_bad = run_cli("codex", "pre-tool", {
                "session_id": "s3", "tool_name": "Bash", "tool_input": {"command": "pytest -q"},
            }, root)
            self.assertEqual(cx_bad.returncode, 2)
            self.assertIn("quiet-run --", cx_bad.stderr)

            # Malformed stdin with --root logs to hook-incidents.jsonl instead of failing silently.
            mal = subprocess.run(
                [sys.executable, str(TOOL), "--host", "codex", "--event", "pre-tool", "--root", str(root)],
                input="{bad json", capture_output=True, text=True, check=False, timeout=30,
            )
            self.assertEqual(mal.returncode, 2)
            inc_rows = [json.loads(ln) for ln in (root / ".agent-cache/hook-incidents.jsonl").read_text().splitlines() if ln]
            self.assertTrue(any(r.get("event") == "pre-tool" and r.get("host") == "codex" for r in inc_rows))

            # Antigravity stop errors return decision/reason cleanly instead of injectSteps.
            ag_err = subprocess.run(
                [sys.executable, str(TOOL), "--host", "antigravity", "--event", "stop", "--root", str(root)],
                input="{bad json", capture_output=True, text=True, check=False, timeout=30,
            )
            self.assertEqual(ag_err.returncode, 0)
            self.assertEqual(json.loads(ag_err.stdout)["decision"], "continue")
            self.assertIn("HOOK_ERROR", json.loads(ag_err.stdout)["reason"])

            # Claude/Codex stop blocks once when active hook-incidents exist, then allows when stop_hook_active is set.
            cx_stop = run_cli("codex", "stop", {"session_id": "s1"}, root)
            self.assertEqual(cx_stop.returncode, 0)
            cx_stop_json = json.loads(cx_stop.stdout)
            self.assertEqual(cx_stop_json["decision"], "block")
            self.assertIn("HOOK_INCIDENTS", cx_stop_json["reason"])

            cx_stop_retry = run_cli("codex", "stop", {"session_id": "s1", "stop_hook_active": True}, root)
            self.assertEqual(cx_stop_retry.returncode, 0)
            self.assertTrue(json.loads(cx_stop_retry.stdout)["continue"])

    def test_start_injects_capabilities_summary_for_owner_and_consumer_layouts(self):
        sample_table = (
            "# Capabilities\n\n"
            "| domain | status | godot entrypoint | web package | owns |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| audio | active | `capabilities/audio/godot/api.gd` | `capabilities/audio/web/index.js` | Deterministic synth and bus routing |\n"
            "| platform-runtime | active | - | `capabilities/platform-runtime/web/index.js` | Persistence and input helpers |\n"
            "| future-ik | future | - | - | Planned IK adapter |\n"
        )

        def fake_invoke(name, root, *args, **kwargs):
            return self.result({"focus": "Keep going", "findings": []})

        def extract_context(host, resp):
            if host == "antigravity":
                return resp["injectSteps"][0]["systemMessage"]["systemMessage"]
            if host == "cursor":
                return resp["additionalContext"]
            return resp["hookSpecificOutput"]["additionalContext"]

        # (a) Owner layout: capabilities/CAPABILITIES.md across all 4 hosts
        with tempfile.TemporaryDirectory() as temp, patch.object(hooks, "invoke", side_effect=fake_invoke):
            root = Path(temp)
            cap_dir = root / "capabilities"
            cap_dir.mkdir()
            (cap_dir / "CAPABILITIES.md").write_text(sample_table, encoding="utf-8")
            (cap_dir / "REGISTRY.json").write_text("{}", encoding="utf-8")
            for host in ("antigravity", "cursor", "claude", "codex"):
                ctx = extract_context(host, hooks.start(root, host=host))
                self.assertIn("RUNTIME_CARD", ctx)
                self.assertIn("CAPABILITIES (source=capabilities/CAPABILITIES.md registry=capabilities/REGISTRY.json):", ctx)
                self.assertIn("- audio [gd/web]: Deterministic synth and bus routing", ctx)
                self.assertIn("- platform-runtime [web]: Persistence and input helpers", ctx)
                self.assertIn("FUTURE (1): future-ik", ctx)
                self.assertLess(ctx.index("RUNTIME_CARD"), ctx.index("CAPABILITIES ("))

        # (b) Consumer layout: deps/gamedev/capabilities/CAPABILITIES.md (and bounding check)
        with tempfile.TemporaryDirectory() as temp, patch.object(hooks, "invoke", side_effect=fake_invoke):
            root = Path(temp)
            cap_dir = root / "deps" / "gamedev" / "capabilities"
            cap_dir.mkdir(parents=True)
            big_rows = [
                f"| dom-{i:02d} | active | `g/{i}.gd` | `w/{i}.js` | {'x' * 200} |"
                for i in range(45)
            ]
            (cap_dir / "CAPABILITIES.md").write_text(
                "# Capabilities\n| domain | status | godot entrypoint | web package | owns |\n| --- | --- | --- | --- | --- |\n"
                + "\n".join(big_rows) + "\n",
                encoding="utf-8",
            )
            ctx = extract_context("codex", hooks.start(root, host="codex"))
            self.assertIn("CAPABILITIES (source=deps/gamedev/capabilities/CAPABILITIES.md):", ctx)
            cap_block = ctx.split("CAPABILITIES (", 1)[1]
            self.assertLessEqual(len(cap_block.splitlines()), hooks.MAX_CAP_LINES)
            self.assertLessEqual(len(("CAPABILITIES (" + cap_block).encode("utf-8")), hooks.MAX_CAP_BYTES)
            self.assertIn("truncated; read deps/gamedev/capabilities/CAPABILITIES.md", cap_block)

        # (c) Neither file exists -> omitted cleanly
        with tempfile.TemporaryDirectory() as temp, patch.object(hooks, "invoke", side_effect=fake_invoke):
            root = Path(temp)
            for host in ("antigravity", "cursor", "claude", "codex"):
                ctx = extract_context(host, hooks.start(root, host=host))
                self.assertIn("RUNTIME_CARD", ctx)
                self.assertNotIn("CAPABILITIES (", ctx)


if __name__ == "__main__":
    unittest.main()
