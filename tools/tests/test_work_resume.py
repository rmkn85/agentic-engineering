"""Tests for tracker-agnostic tools/work_resume.py across Git, Beads, and GitHub trackers."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "work_resume.py"
GIT = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-c", "commit.gpgsign=false"]


class WorkResumeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        subprocess.run(GIT + ["init", "-q", "-b", "main"], cwd=self.root, check=True)
        self.commit("README.md", "# Demo\n", "chore: initial commit")

    def write(self, rel: str, content: str) -> None:
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def commit(self, rel: str, content: str, subject: str) -> None:
        self.write(rel, content)
        subprocess.run(GIT + ["add", "-A"], cwd=self.root, check=True)
        subprocess.run(GIT + ["commit", "-qm", subject], cwd=self.root, check=True)

    def run_resume(self, *args: str, env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [sys.executable, str(TOOL), "--root", str(self.root), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if check:
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        return result

    def test_auto_detects_project_work_text_and_json(self) -> None:
        self.write("work/frontier.json", json.dumps({
            "schema": "work-frontier/v1",
            "repository": "acme/demo",
            "objective": "Ship clean tracker resume",
            "mode": "product",
            "product": ["T-1", "T-2"],
            "maintenance": [],
            "parallel": [],
        }))
        self.write("work/tasks/T-1.json", json.dumps({
            "schema": "task-record/v1",
            "id": "T-1",
            "title": "Build core feature",
            "status": "in-progress",
            "outcome": "Core works",
            "depends": [],
            "acceptance": ["Tests pass"],
            "evidence": ["src/core.py"],
            "current": {"summary": "Halfway done", "nextAction": "Finish tests", "blockers": []},
        }))
        self.write("work/tasks/T-2.json", json.dumps({
            "schema": "task-record/v1",
            "id": "T-2",
            "title": "Polish docs",
            "status": "planned",
            "outcome": "Docs updated",
            "depends": ["T-1"],
            "acceptance": ["Docs clean"],
            "evidence": [],
            "current": {"summary": "Waiting", "nextAction": "Update README", "blockers": []},
        }))

        text = self.run_resume().stdout
        self.assertIn("acme/demo | tracker=project-work branch=main", text)
        self.assertIn("T-1 [in-progress]", text)
        self.assertIn("T-2 [waiting: T-1 (open)]", text)

        payload = json.loads(self.run_resume("--json").stdout)
        self.assertEqual(payload["tracker"], "project-work")
        self.assertEqual(payload["repositories"][0]["active"][0]["id"], "T-1")

    def test_auto_detects_beads_and_bounds_max_tasks(self) -> None:
        rows = [
            {"id": "bd-1", "title": "Done prerequisite", "status": "closed"},
            {"id": "bd-2", "title": "Active item", "status": "in_progress", "updated_at": "2026-12-12"},
            {"id": "bd-3", "title": "Ready item 1", "status": "open", "dependencies": [{"depends_on_id": "bd-1", "type": "blocks"}]},
            {"id": "bd-4", "title": "Ready item 2", "status": "open"},
            {"id": "bd-5", "title": "Blocked item", "status": "open", "blocked_by": ["bd-2"]},
        ]
        self.commit(".beads/issues.jsonl", "".join(json.dumps(r) + "\n" for r in rows), "chore: beads")

        payload = json.loads(self.run_resume("--max-tasks", "1", "--json").stdout)
        self.assertEqual(payload["tracker"], "beads")
        self.assertEqual([item["id"] for item in payload["active"]], ["bd-2"])
        self.assertEqual([item["id"] for item in payload["ready"]], ["bd-3"])
        self.assertEqual(payload["totalReady"], 2)
        self.assertEqual([item["id"] for item in payload["blocked"]], ["bd-5"])

        text = self.run_resume("--max-tasks", "1").stdout
        self.assertIn("tracker=beads", text)
        self.assertIn("... 1 more ready task(s)", text)

    def test_auto_detects_standalone_git_json_tasks_json_and_directory(self) -> None:
        self.commit("tasks.json", json.dumps({"tasks": [
            {"id": "G-1", "title": "Active git task", "status": "in-progress"},
            {"id": "G-2", "title": "Ready git task", "status": "open"},
        ]}), "chore: tasks")
        payload = json.loads(self.run_resume("--json").stdout)
        self.assertEqual(payload["tracker"], "git-json")
        self.assertEqual([i["id"] for i in payload["active"]], ["G-1"])
        self.assertEqual([i["id"] for i in payload["ready"]], ["G-2"])

        (self.root / "tasks.json").unlink()
        self.write("work/tasks/DIR-1.json", json.dumps({
            "id": "DIR-1", "title": "Standalone directory task", "status": "in-progress", "depends": [],
        }))
        dir_payload = json.loads(self.run_resume("--json").stdout)
        self.assertEqual(dir_payload["tracker"], "git-json")
        self.assertEqual([i["id"] for i in dir_payload["active"]], ["DIR-1"])

    def test_github_issues_explicit_configured_offline_auto_and_safety_refusal(self) -> None:
        bin_dir = self.root / ".fakebin"
        bin_dir.mkdir()
        marker = self.root / "gh-invoked"
        rows = [
            {"number": 42, "title": "Implement adapter", "state": "OPEN", "updatedAt": "2026-12-12T00:00:00Z", "labels": [{"name": "in-progress"}], "url": "https://example.invalid/42"},
            {"number": 43, "title": "Follow-up test", "state": "OPEN", "updatedAt": "2026-12-12T00:00:00Z", "labels": []},
        ]
        (bin_dir / "gh").write_text(
            f"#!{sys.executable}\nimport json, pathlib\npathlib.Path({str(marker)!r}).write_text('1')\nprint(json.dumps({rows!r}))\n",
            encoding="utf-8",
        )
        (bin_dir / "gh").chmod(0o755)
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}

        # --tracker auto without audit.json tasks_command stays strictly offline and never invokes gh.
        offline = json.loads(self.run_resume("--json", env=env).stdout)
        self.assertEqual(offline["tracker"], "none")
        self.assertFalse(marker.exists())

        # Explicit --tracker github invokes read-only gh issue list cleanly.
        explicit = json.loads(self.run_resume("--tracker", "github", "--json", env=env).stdout)
        self.assertTrue(marker.exists())
        self.assertEqual(explicit["tracker"], "github")
        self.assertEqual([i["id"] for i in explicit["active"]], ["#42"])
        self.assertEqual([i["id"] for i in explicit["ready"]], ["#43"])

        # Configured read-only tasks_command activates github in --tracker auto mode.
        self.write(".agent/audit.json", json.dumps({"tasks_command": ["gh", "issue", "list", "--json", "number,title,state,updatedAt,labels"]}))
        configured = self.run_resume(env=env).stdout
        self.assertIn("tracker=github", configured)
        self.assertIn("#42 [in-progress updated=2026-12-12T00:00:00Z] Implement adapter", configured)

        # Mutating gh command in .agent/audit.json is refused cleanly.
        self.write(".agent/audit.json", json.dumps({"tasks_command": ["gh", "issue", "close", "42"]}))
        refused = self.run_resume(env=env, check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("Refused unsafe tasks_command", refused.stderr)

    def test_text_output_includes_runtime_card_unless_no_card_or_json(self) -> None:
        with_card = self.run_resume().stdout
        self.assertIn("RUNTIME_CARD ", with_card)
        without_card = self.run_resume("--no-card").stdout
        self.assertNotIn("RUNTIME_CARD ", without_card)
        payload = json.loads(self.run_resume("--json").stdout)
        self.assertIn("tracker", payload)


if __name__ == "__main__":
    unittest.main()
