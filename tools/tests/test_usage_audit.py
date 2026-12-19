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


if __name__ == "__main__":
    unittest.main()
