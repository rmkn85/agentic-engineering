"""Tests for tools/telemetry_log.py and runtime tool telemetry emission."""
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import efficiency_guard
import post_edit_check
import quiet_run
import telemetry_log


class TelemetryLogTests(unittest.TestCase):
    def test_local_and_anonymized_central_rollup_privacy(self):
        with tempfile.TemporaryDirectory() as tmp_ae, tempfile.TemporaryDirectory() as tmp_repo:
            ae_root = Path(tmp_ae)
            repo = Path(tmp_repo) / "secret-project-name"
            repo.mkdir()
            telemetry_log.record_event(
                repo,
                "efficiency_guard",
                "deny",
                {"rule_id": "code_grep", "cmd_head": "/home/alice/bin/rg --secret-flag", "note": "private text here"},
                session="private-session-uuid-1234",
                ae_root=ae_root,
            )
            local_rows = telemetry_log.read_events(repo / telemetry_log.LOCAL_REL)
            self.assertEqual(len(local_rows), 1)
            self.assertEqual(local_rows[0]["session"], "private-session-uuid-1234")

            rollup_path = ae_root / telemetry_log.ROLLUP_REL
            raw_rollup = rollup_path.read_text(encoding="utf-8")
            self.assertNotIn("secret-project-name", raw_rollup)
            self.assertNotIn("private-session-uuid-1234", raw_rollup)
            self.assertNotIn("/home/alice", raw_rollup)
            self.assertNotIn("--secret-flag", raw_rollup)
            self.assertNotIn("private text", raw_rollup)
            row = json.loads(raw_rollup.strip())
            self.assertEqual(len(row["repo_hash"]), 8)
            self.assertEqual(len(row["session_hash"]), 8)
            self.assertEqual(row["m"]["rule_id"], "code_grep")

    def test_temp_and_unittest_isolation_skip_real_ae_rollup(self):
        with tempfile.TemporaryDirectory() as tmp_repo:
            repo = Path(tmp_repo)
            self.assertFalse(telemetry_log._should_write_rollup(repo, telemetry_log.AE_ROOT, True))
            real_rollup = telemetry_log.AE_ROOT / telemetry_log.ROLLUP_REL
            before = real_rollup.read_text(encoding="utf-8") if real_rollup.is_file() else None
            telemetry_log.record_event(repo, "quiet_run", "exec", {"exit_code": 0})
            after = real_rollup.read_text(encoding="utf-8") if real_rollup.is_file() else None
            self.assertEqual(before, after)

    def test_opt_out_env_disables_all_writes(self):
        with tempfile.TemporaryDirectory() as tmp_ae, tempfile.TemporaryDirectory() as tmp_repo:
            ae_root = Path(tmp_ae)
            repo = Path(tmp_repo)
            with patch.dict(os.environ, {"AE_TELEMETRY": "0"}):
                telemetry_log.record_event(repo, "quiet_run", "exec", {"exit_code": 0}, ae_root=ae_root)
            self.assertFalse((repo / telemetry_log.LOCAL_REL).exists())
            self.assertFalse((ae_root / telemetry_log.ROLLUP_REL).exists())

    def test_dedupe_key_and_rotation(self):
        with tempfile.TemporaryDirectory() as tmp_ae, tempfile.TemporaryDirectory() as tmp_repo:
            ae_root = Path(tmp_ae)
            repo = Path(tmp_repo)
            telemetry_log.record_event(repo, "usage_audit", "transcript_audit", {"output_tokens": 10}, ae_root=ae_root, dedupe_key="k1")
            telemetry_log.record_event(repo, "usage_audit", "transcript_audit", {"output_tokens": 10}, ae_root=ae_root, dedupe_key="k1")
            self.assertEqual(len(telemetry_log.read_events(repo / telemetry_log.LOCAL_REL)), 1)
            self.assertEqual(len(telemetry_log.read_events(ae_root / telemetry_log.ROLLUP_REL)), 1)

            with patch.object(telemetry_log, "MAX_BYTES", 50):
                telemetry_log.record_event(repo, "usage_audit", "transcript_audit", {"output_tokens": 20}, ae_root=ae_root, dedupe_key="k2")
            self.assertTrue((repo / ".agent-cache" / "telemetry.jsonl.1").is_file())
            self.assertEqual(len(telemetry_log.read_events(repo / telemetry_log.LOCAL_REL)), 1)

    def test_report_export_and_prune_cli(self):
        with tempfile.TemporaryDirectory() as tmp_ae, tempfile.TemporaryDirectory() as tmp_repo:
            ae_root = Path(tmp_ae)
            repo = Path(tmp_repo)
            telemetry_log.record_event(
                repo, "efficiency_guard", "deny", {"rule_id": "code_grep", "cmd_head": "rg"},
                session="s1", ae_root=ae_root,
            )
            telemetry_log.record_event(
                repo, "quiet_run", "exec",
                {"cmd_head": "pytest", "exit_code": 0, "elapsed_ms": 120, "log_bytes": 1000, "emitted_bytes": 200, "saved_bytes": 800},
                session="s1", ae_root=ae_root,
            )
            old_path = ae_root / telemetry_log.ROLLUP_REL
            old_date = (dt.datetime.now(dt.UTC).date() - dt.timedelta(days=120)).isoformat()
            old_row = {
                "schema": telemetry_log.SCHEMA,
                "time": f"{old_date}T00:00:00+00:00",
                "date": old_date,
                "tool": "ae_graph",
                "event": "query",
                "repo_hash": "deadbeef",
                "session_hash": "cafebabe",
                "platform": "linux/x86_64",
                "m": {"subcommand": "find", "elapsed_ms": 50, "hits": 0},
            }
            with old_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(old_row) + "\n")

            rep_json = subprocess.run(
                [sys.executable, str(TOOLS / "telemetry_log.py"), "report", "--central", "--ae", str(ae_root), "--json"],
                capture_output=True, text=True, check=True,
            )
            data = json.loads(rep_json.stdout)
            self.assertEqual(data["total_events"], 3)
            self.assertEqual(data["efficiency_guard"]["deny"], 1)
            self.assertEqual(data["quiet_run"]["saved_bytes"], 800)
            self.assertEqual(data["ae_graph"]["zero_hits"], 1)

            rep_tsv = subprocess.run(
                [sys.executable, str(TOOLS / "telemetry_log.py"), "report", "--central", "--ae", str(ae_root), "--since-days", "30"],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("TELEMETRY events=2", rep_tsv.stdout)
            self.assertIn("efficiency_guard", rep_tsv.stdout)
            self.assertIn("quiet_run", rep_tsv.stdout)

            exp_jsonl = subprocess.run(
                [sys.executable, str(TOOLS / "telemetry_log.py"), "export", "--central", "--ae", str(ae_root), "--format", "jsonl"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(exp_jsonl.stdout.strip().splitlines()), 3)

            exp_csv = subprocess.run(
                [sys.executable, str(TOOLS / "telemetry_log.py"), "export", "--central", "--ae", str(ae_root), "--format", "csv"],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(len(exp_csv.stdout.strip().splitlines()), 4)

            pruned = subprocess.run(
                [sys.executable, str(TOOLS / "telemetry_log.py"), "prune", "--central", "--ae", str(ae_root), "--keep-days", "90"],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("TELEMETRY_PRUNED kept=2 dropped=1", pruned.stdout)

    def test_runtime_tools_emit_telemetry(self):
        with tempfile.TemporaryDirectory() as tmp_ae, tempfile.TemporaryDirectory() as tmp_repo:
            ae_root = Path(tmp_ae)
            repo = Path(tmp_repo)
            subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
            (repo / ".gitignore").write_text(".agent-cache/\n", encoding="utf-8")
            (repo / "app.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
            (repo / "bad.json").write_text("{bad", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", ".gitignore", "app.py"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "init"],
                check=True,
            )

            allowed, _ = efficiency_guard.evaluate("rg hello app.py", repo, session="s1", ae_root=ae_root)
            self.assertFalse(allowed)

            with patch.dict(os.environ, {"QUIET_RUN_LOG_DIR": str(repo / ".agent-cache" / "logs")}), redirect_stdout(io.StringIO()):
                rc = quiet_run.main(["--", sys.executable, "-c", "print('ok')"])
            self.assertEqual(rc, 0)

            code_ok, _ = post_edit_check.check_file(repo, repo / "app.py", ae_root=ae_root)
            code_bad, _ = post_edit_check.check_file(repo, repo / "bad.json", ae_root=ae_root)
            self.assertEqual(code_ok, 0)
            self.assertEqual(code_bad, 1)

            from ae_graph import cli as ae_graph_cli
            with redirect_stdout(io.StringIO()):
                rc_g = ae_graph_cli.main(["find", "hello", "--repo", str(repo)])
            self.assertEqual(rc_g, 0)

            rows = telemetry_log.read_events(repo / telemetry_log.LOCAL_REL)
            tools_seen = {r["tool"] for r in rows}
            self.assertEqual(tools_seen, {"efficiency_guard", "quiet_run", "post_edit_check", "ae_graph"})
            graph_row = next(r for r in rows if r["tool"] == "ae_graph")
            self.assertEqual(graph_row["m"]["subcommand"], "find")
            self.assertGreaterEqual(graph_row["m"]["hits"], 1)


if __name__ == "__main__":
    unittest.main()
