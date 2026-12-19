"""Tests for tools/tool_feedback.py and its integration with agent_hooks.py."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import agent_hooks
import tool_feedback

FEEDBACK_PY = TOOLS / "tool_feedback.py"


class ToolFeedbackTests(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(FEEDBACK_PY), *args],
            capture_output=True, text=True, check=False,
        )

    def _init_repo(self, root: Path) -> None:
        (root / ".git").mkdir()
        subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
        (root / "app.py").write_text("x = 1\n", encoding="utf-8")
        (root / ".gitignore").write_text(".agent-cache/\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "add", "app.py", ".gitignore"], check=True)
        subprocess.run(
            ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "init"],
            check=True,
        )

    def test_report_dedupes_list_and_resolve_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rep1 = self._run_cli(
                "report", "--repo", str(root), "--tool", "quiet-run",
                "--symptom", "missing-output", "--detail", "empty excerpt on failure",
                "--repro", "quiet-run -- fail",
            )
            self.assertEqual(rep1.returncode, 0, rep1.stderr)
            self.assertIn("TOOL_DEFECT_LOGGED id=", rep1.stdout)
            id1 = rep1.stdout.split("id=", 1)[1].split()[0]

            rep2 = self._run_cli(
                "report", "--repo", str(root), "--tool", "quiet-run",
                "--symptom", "missing-output", "--detail", "empty excerpt on failure",
            )
            self.assertEqual(rep2.returncode, 0, rep2.stderr)
            self.assertIn(f"id={id1}", rep2.stdout)

            lst = json.loads(self._run_cli("list", "--repo", str(root), "--json").stdout)
            self.assertEqual(lst["count"], 1)
            self.assertEqual(lst["items"][0]["id"], id1)

            res = self._run_cli("resolve", "--repo", str(root), "--id", id1, "--fix", "fixed excerpt write")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("TOOL_DEFECT_RESOLVED", res.stdout)

            lst_after = json.loads(self._run_cli("list", "--repo", str(root), "--json").stdout)
            self.assertEqual(lst_after["count"], 0)
            resolved_path = root / tool_feedback.RESOLVED_REL
            self.assertTrue(resolved_path.is_file())
            resolved_row = json.loads(resolved_path.read_text(encoding="utf-8").strip())
            self.assertEqual(resolved_row["status"], "resolved")
            self.assertEqual(resolved_row["fix"], "fixed excerpt write")

            missing = self._run_cli("resolve", "--repo", str(root), "--id", "deadbeef0000", "--fix", "none")
            self.assertNotEqual(missing.returncode, 0)

    def test_tool_defect_surfaces_in_agent_hooks_start_and_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._init_repo(root)
            rep = self._run_cli(
                "report", "--repo", str(root), "--tool", "ae-graph",
                "--symptom", "missing-symbol", "--detail", "missed JustWrittenClass",
            )
            self.assertEqual(rep.returncode, 0, rep.stderr)
            defect_id = rep.stdout.split("id=", 1)[1].split()[0]

            started = agent_hooks.start(root, host="antigravity")
            start_msg = started["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("HOOK_INCIDENTS_PRESENT", start_msg)

            stopped = agent_hooks.stop(root, {"session_id": "s1"}, host="antigravity")
            self.assertEqual(stopped.get("decision"), "continue")
            self.assertIn("tool_defect", stopped.get("reason", ""))
            self.assertIn("ae-graph", stopped.get("reason", ""))
            self.assertIn("missed JustWrittenClass", stopped.get("reason", ""))

            res = self._run_cli("resolve", "--repo", str(root), "--id", defect_id, "--fix", "indexed properly")
            self.assertEqual(res.returncode, 0, res.stderr)
            stopped_after = agent_hooks.stop(root, {"session_id": "s2"}, host="antigravity")
            self.assertEqual(stopped_after, {})


if __name__ == "__main__":
    unittest.main()
