"""Tests for tools/usage_audit.py offline transcript waste scorecard."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "usage_audit.py"


class UsageAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _run_audit(self, events: list[dict]) -> tuple[subprocess.CompletedProcess[str], dict[str, int]]:
        tpath = self.root / "transcript.jsonl"
        tpath.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        res = subprocess.run(
            [sys.executable, str(TOOL), "--transcript", str(tpath)],
            capture_output=True, text=True, check=False,
        )
        scores = {}
        if res.returncode == 0:
            for line in res.stdout.strip().splitlines():
                k, v = line.split("\t", 1)
                scores[k] = int(v)
        return res, scores

    def test_clean_transcript_outputs_exact_six_line_zero_waste_scorecard(self):
        events = [
            {"type": "PLANNER_RESPONSE", "tool_calls": [
                {"name": "run_command", "arguments": {"CommandLine": "python3 tools/symbol_index.py find --repo . Engine"}},
            ]},
            {"type": "TOOL_RESPONSE", "source": "TOOL", "content": "app.py:3\tclass\tEngine\tclass Engine\n"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [
                {"name": "read_file", "arguments": {"Path": "app.py", "StartLine": 1, "EndLine": 40}},
                {"name": "edit_file", "arguments": {"Path": "app.py"}},
                {"name": "read_file", "arguments": {"Path": "app.py", "StartLine": 1, "EndLine": 40}},
            ]},
        ]
        res, scores = self._run_audit(events)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(len(res.stdout.strip().splitlines()), 6)
        self.assertEqual(scores["raw_tool_bytes"], len("app.py:3\tclass\tEngine\tclass Engine\n"))
        self.assertEqual(scores["polling_loops"], 0)
        self.assertEqual(scores["repeated_banner_hits"], 0)
        self.assertEqual(scores["verbose_json_bytes"], 0)
        self.assertEqual(scores["duplicate_reads"], 0)
        self.assertEqual(scores["unindexed_rg_calls"], 0)

    def test_detects_polling_loops_and_shell_sleep_loops(self):
        events = [
            {"type": "PLANNER_RESPONSE", "tool_calls": [
                {"name": "manage_task", "arguments": {"Action": "status", "TaskId": "t1"}},
                {"name": "run_command", "arguments": {"CommandLine": "ls -la logs/"}},
                {"name": "run_command", "arguments": {"CommandLine": "tail -n 20 logs/t1.log"}},
                {"name": "edit_file", "arguments": {"Path": "a.py"}},
                {"name": "run_command", "arguments": {"CommandLine": "while true; do cat status; sleep 2; done"}},
            ]},
        ]
        res, scores = self._run_audit(events)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(scores["polling_loops"], 2)

    def test_detects_repeated_banners_and_verbose_json_dumps(self):
        pretty = json.dumps({"streams": [{"codec_name": "h264", "width": 1280}]}, indent=2)
        phase_dump = 'PHASE_DONE {"tick": 100, "ms": 4.2}'
        banner = "Engine v4.3.0.stable.official\nVulkan API 1.3.280 - Forward+\n"
        events = [
            {"type": "item.completed", "item": {"id": "1", "type": "command_execution", "command": "run1", "aggregated_output": banner + "ok\n"}},
            {"type": "item.completed", "item": {"id": "2", "type": "command_execution", "command": "run2", "aggregated_output": banner + pretty + "\n"}},
            {"type": "item.completed", "item": {"id": "3", "type": "command_execution", "command": "run3", "aggregated_output": banner + phase_dump + "\n"}},
        ]
        res, scores = self._run_audit(events)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertGreaterEqual(scores["repeated_banner_hits"], 2)
        self.assertEqual(scores["verbose_json_bytes"], len(pretty.encode("utf-8")) + len(phase_dump.encode("utf-8")))
        self.assertGreater(scores["raw_tool_bytes"], scores["verbose_json_bytes"])

    def test_detects_duplicate_reads_and_unindexed_rg_calls(self):
        events = [
            {"type": "PLANNER_RESPONSE", "tool_calls": [
                {"name": "read_file", "arguments": {"Path": "src/main.py"}},
                {"name": "read_file", "arguments": {"Path": "src/main.py", "StartLine": 1, "EndLine": 50}},
                {"name": "run_command", "arguments": {"CommandLine": "rg -n 'Step' src/"}},
                {"name": "run_command", "arguments": {"CommandLine": "grep -rn 'Step' src/"}},
                {"name": "run_command", "arguments": {"CommandLine": "python3 test.py | grep PASS"}},
                {"name": "grep_search", "arguments": {"Query": "Step"}},
            ]},
        ]
        res, scores = self._run_audit(events)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(scores["duplicate_reads"], 1)
        self.assertEqual(scores["unindexed_rg_calls"], 3)

    def test_missing_transcript_exits_two_and_malformed_lines_are_skipped(self):
        missing = subprocess.run(
            [sys.executable, str(TOOL), "--transcript", str(self.root / "absent.jsonl")],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(missing.returncode, 2)
        tpath = self.root / "mixed.jsonl"
        tpath.write_text("{not json\n" + json.dumps({"role": "tool", "content": "abc"}) + "\n", encoding="utf-8")
        res = subprocess.run(
            [sys.executable, str(TOOL), "--transcript", str(tpath)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("raw_tool_bytes\t3", res.stdout)

    def test_compact_single_line_json_and_single_status_are_not_penalized(self):
        compact = json.dumps({"action": "open", "branch": "work/demo", "elapsedMs": 12.4})
        events = [
            {"type": "PLANNER_RESPONSE", "tool_calls": [
                {"name": "manage_task", "arguments": {"Action": "status", "TaskId": "t1"}},
                {"name": "run_command", "arguments": {"CommandLine": "python3 tools/symbol_index.py build --repo ."}},
            ]},
            {"type": "TOOL_RESPONSE", "source": "TOOL", "content": compact + "\n"},
            {"type": "TOOL_RESPONSE", "source": "TOOL", "content": "INDEX_OK files=10 symbols=20 env=1 targets=2 updated=1 cached=9 ms=5\n"},
        ]
        res, scores = self._run_audit(events)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(scores["polling_loops"], 0)
        self.assertEqual(scores["verbose_json_bytes"], 0)
        self.assertEqual(scores["unindexed_rg_calls"], 0)

    def test_shell_cat_duplicate_reads_and_git_grep_detected(self):
        events = [
            {"type": "PLANNER_RESPONSE", "tool_calls": [
                {"name": "run_command", "arguments": {"CommandLine": "cat src/mod.py"}},
                {"name": "run_command", "arguments": {"CommandLine": "cat src/mod.py"}},
                {"name": "run_command", "arguments": {"CommandLine": "git grep compute_score"}},
            ]},
        ]
        res, scores = self._run_audit(events)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(scores["duplicate_reads"], 1)
        self.assertEqual(scores["unindexed_rg_calls"], 1)

    def test_exempts_ae_graph_and_counts_python_workarounds_and_hook_denials(self):
        events = [
            {"type": "PLANNER_RESPONSE", "tool_calls": [
                {"name": "run_command", "arguments": {"CommandLine": "./tools/ae-graph find foo --repo ."}},
                {"name": "run_command", "arguments": {"CommandLine": "ast-grep run -p 'def $F' src/"}},
                {"name": "run_command", "arguments": {"CommandLine": 'python3 -c "import os; print(list(os.walk(\'.\')))"'}},
            ]},
            {"type": "TOOL_RESPONSE", "source": "TOOL", "content": "tool call denied: efficiency-guard (code_grep): Use ae-graph\n"},
            {"type": "TOOL_RESPONSE", "source": "TOOL", "content": "LOOP_STOP: blocked 3x consecutively\n"},
        ]
        res, scores = self._run_audit(events)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(scores["unindexed_rg_calls"], 0)
        self.assertEqual(scores["python_search_workarounds"], 1)
        self.assertEqual(scores["hook_denials"], 2)

        tpath = self.root / "transcript.jsonl"
        ext = subprocess.run([sys.executable, str(TOOL), "--extended", "--transcript", str(tpath)], capture_output=True, text=True, check=True)
        self.assertEqual(len(ext.stdout.strip().splitlines()), 8)

    def test_antigravity_generic_strips_envelope_and_gates_hook_denials_on_error(self):
        env_ok = (
            "Created At: 2026-12-18T17:49:50+02:00\nCompleted At: 2026-12-18T17:49:51+02:00\n"
            "Created At: 2026-12-18T17:49:50+02:00\nCompleted At: 2026-12-18T17:49:51+02:00\n"
            "Showing lines 1-5 of 5\n1: return 'efficiency-guard (unbounded): example'\n"
        )
        env_ok_2 = (
            "Created At: 2026-12-18T17:50:00+02:00\nCompleted At: 2026-12-18T17:50:01+02:00\n"
            "Command exited with code 0.\n\nCommand output:\nLOOP_STOP: documented string in source\n"
        )
        env_err_deny = (
            "Created At: 2026-12-18T17:51:00+02:00\nCompleted At: 2026-12-18T17:51:01+02:00\n"
            "Encountered error in step execution: tool call denied by pre-tool hook: efficiency-guard (unbounded): wrap ls\n"
        )
        env_err_missing = (
            "Created At: 2026-12-18T17:52:00+02:00\nCompleted At: 2026-12-18T17:52:01+02:00\n"
            "Encountered error in step execution: file does not exist\n"
        )
        events = [
            {"type": "GENERIC", "status": "DONE", "content": env_ok, "truncated_fields": ["content"]},
            {"type": "GENERIC", "status": "DONE", "content": env_ok_2},
            {"type": "GENERIC", "status": "ERROR", "error": "tool call denied by pre-tool hook: efficiency-guard (unbounded)", "content": env_err_deny},
            {"type": "GENERIC", "status": "ERROR", "error": "file does not exist", "content": env_err_missing},
        ]
        tpath = self.root / "ag.jsonl"
        tpath.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        res = subprocess.run([sys.executable, str(TOOL), "--transcript", str(tpath), "--json"], capture_output=True, text=True, check=True)
        data = json.loads(res.stdout)
        self.assertGreater(data["raw_tool_bytes"], 0)
        self.assertEqual(data["repeated_banner_hits"], 0)
        self.assertEqual(data["hook_denials"], 1)
        self.assertEqual(data["telemetry"]["tool_errors"], 2)
        self.assertEqual(data["telemetry"]["truncated_outputs"], 1)

    def test_antigravity_tokens_models_and_ae_tool_calls(self):
        events = [
            {"type": "USER_INPUT", "created_at": "2026-12-19T10:00:00+00:00", "content": "hi"},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-19T10:00:05+00:00",
                "model": "model-a",
                "input_tokens": 1000,
                "cache_read_tokens": 800,
                "output_tokens": 100,
                "tool_calls": [
                    {"name": "run_command", "arguments": {"CommandLine": "./tools/ae-graph find foo --repo ."}},
                    {"name": "run_command", "arguments": {"CommandLine": "python3 tools/quiet_run.py -- pytest -q"}},
                ],
            },
            {
                "type": "CHECKPOINT",
                "created_at": "2026-12-19T10:01:00+00:00",
                "input_tokens": 500,
                "cache_read_tokens": 200,
                "output_tokens": 50,
            },
        ]
        tpath = self.root / "ag_tel.jsonl"
        tpath.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        res_tel = subprocess.run([sys.executable, str(TOOL), "--transcript", str(tpath), "--telemetry"], capture_output=True, text=True, check=True)
        self.assertIn("cache_hit_pct\t40.0", res_tel.stdout)
        self.assertIn("ae_tool_calls\t2", res_tel.stdout)
        self.assertIn("model\tmodel-a\tsteps=1\tin=1000\tcache=800\tout=100", res_tel.stdout)

        res_json = subprocess.run([sys.executable, str(TOOL), "--transcript", str(tpath), "--json"], capture_output=True, text=True, check=True)
        tel = json.loads(res_json.stdout)["telemetry"]
        self.assertEqual(tel["user_turns"], 1)
        self.assertEqual(tel["planner_steps"], 1)
        self.assertEqual(tel["checkpoints"], 1)
        self.assertEqual(tel["input_tokens"], 1500)
        self.assertEqual(tel["cache_read_tokens"], 1000)
        self.assertEqual(tel["output_tokens"], 150)
        self.assertEqual(tel["duration_s"], 60.0)

    def test_scan_antigravity_prefers_full_and_logs_telemetry(self):
        with tempfile.TemporaryDirectory() as tmp_ae, tempfile.TemporaryDirectory() as tmp_repo:
            brain = self.root / "brain"
            logs = brain / "conv-12345678" / ".system_generated" / "logs"
            logs.mkdir(parents=True)
            compact = [
                {"type": "PLANNER_RESPONSE", "model": "m1", "input_tokens": 100, "cache_read_tokens": 50, "output_tokens": 10},
                {"type": "GENERIC", "status": "DONE", "content": "Created At: 2026-12-19T10:00:00+00:00\nshort\n"},
            ]
            full = [
                {"type": "PLANNER_RESPONSE", "model": "m1", "input_tokens": 100, "cache_read_tokens": 50, "output_tokens": 10},
                {"type": "GENERIC", "status": "DONE", "content": "Created At: 2026-12-19T10:00:00+00:00\nmuch longer full transcript body\n"},
            ]
            (logs / "transcript.jsonl").write_text("\n".join(json.dumps(e) for e in compact) + "\n", encoding="utf-8")
            (logs / "transcript_full.jsonl").write_text("\n".join(json.dumps(e) for e in full) + "\n", encoding="utf-8")

            scan = subprocess.run(
                [sys.executable, str(TOOL), "--scan-antigravity", str(brain), "--log-telemetry", "--repo", tmp_repo, "--ae", tmp_ae, "--json"],
                capture_output=True, text=True, check=True,
            )
            payload = json.loads(scan.stdout)
            self.assertEqual(payload["total"]["sessions"], 1)
            self.assertEqual(payload["total"]["tool_bytes"], len("much longer full transcript body"))

            rep = subprocess.run(
                [sys.executable, str(TOOL.parent / "telemetry_log.py"), "report", "--repo", tmp_repo, "--ae", tmp_ae, "--json"],
                capture_output=True, text=True, check=True,
            )
            rep_data = json.loads(rep.stdout)
            self.assertEqual(rep_data["usage_audit"]["sessions"], 1)
            self.assertEqual(rep_data["usage_audit"]["input_tokens"], 100)
            self.assertEqual(rep_data["usage_audit"]["by_model"]["m1"]["steps"], 1)


if __name__ == "__main__":
    unittest.main()
