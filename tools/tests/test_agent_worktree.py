import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS_DIR = Path(__file__).resolve().parents[1]
TOOL = TOOLS_DIR / "agent_worktree.py"


class AgentWorktreeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name).resolve()
        self.repo = self.workspace / "sample-repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit(".gitignore", ".build/\n")
        self.commit("README.md", "root\n")
        self.commit("src/main.py", "print('ok')\n")
        self.commit("tests/test_main.py", "def test_x(): pass\n")
        self.commit("evidence/heavy.bin", "0" * 50000)
        self.commit(
            ".worktree-profiles.json",
            json.dumps(
                {
                    "schemaVersion": 1,
                    "admittedBinaryRoots": ["assets"],
                    "profiles": {
                        "default": {
                            "description": "Code and tests without heavy evidence",
                            "mode": "cone",
                            "include": ["src", "tests"],
                        },
                        "src-only": {
                            "description": "Code only",
                            "mode": "cone",
                            "include": ["src"],
                        },
                        "full": {
                            "description": "Full tree",
                            "mode": "full",
                        },
                    },
                }
            )
            + "\n",
        )
        self.addCleanup(self._stop_all_daemons)

    def _stop_all_daemons(self):
        subprocess.run(["git", "-C", str(self.repo), "fsmonitor--daemon", "stop"], capture_output=True)
        wt_root = self.workspace / ".worktrees" / self.repo.name
        if wt_root.is_dir():
            for child in wt_root.iterdir():
                if child.is_dir():
                    subprocess.run(["git", "-C", str(child), "fsmonitor--daemon", "stop"], capture_output=True)

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
            cwd=cwd or self.repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def commit(self, rel, text, cwd=None):
        root = cwd or self.repo
        fp = root / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(text)
        self.git("add", "-f", rel, cwd=root)
        self.git("commit", "-qm", f"add {rel}", cwd=root)

    def test_open_sparse_cone_excludes_heavy_directory_and_close_retires_cleanly(self):
        res = self.run_cli("open", "--repo", str(self.repo), "--branch", "feat/lean", "--json")
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        data = json.loads(res.stdout)
        wt = Path(data["path"])
        self.assertEqual(data["profile"], "default")
        self.assertTrue(data["sparse"])
        self.assertTrue((wt / "README.md").is_file())
        self.assertTrue((wt / "src/main.py").is_file())
        self.assertTrue((wt / "tests/test_main.py").is_file())
        self.assertFalse((wt / "evidence").exists())
        self.assertEqual(self.git("status", "--porcelain", cwd=wt).strip(), "")

        # Merged into main cleanly -> close removes worktree and merged branch.
        self.commit("src/feature.py", "x = 1\n", cwd=wt)
        self.git("merge", "-q", "--no-ff", "-m", "merge feat/lean", "feat/lean")
        closed = self.run_cli("close", "--path", str(wt), "--delete-branch", "--json")
        self.assertEqual(closed.returncode, 0, closed.stderr + closed.stdout)
        c_data = json.loads(closed.stdout)
        self.assertEqual(c_data["status"], "closed")
        self.assertTrue(c_data["branchDeleted"])
        self.assertFalse(wt.exists())

    def test_open_reuse_reapplies_profile_cleanly(self):
        first = self.run_cli("open", "--repo", str(self.repo), "--branch", "feat/reuse", "--profile", "default", "--json")
        self.assertEqual(first.returncode, 0, first.stdout)
        wt = Path(json.loads(first.stdout)["path"])
        self.assertTrue((wt / "tests/test_main.py").is_file())

        reused = self.run_cli(
            "open",
            "--repo",
            str(self.repo),
            "--branch",
            "feat/reuse",
            "--profile",
            "src-only",
            "--reuse",
            "--json",
        )
        self.assertEqual(reused.returncode, 0, reused.stdout)
        r_data = json.loads(reused.stdout)
        self.assertTrue(r_data["reused"])
        self.assertEqual(r_data["profile"], "src-only")
        self.assertFalse((wt / "tests").exists())

    def test_open_rejects_nested_worktree_path_and_enforces_cap(self):
        nested = self.run_cli(
            "open",
            "--repo",
            str(self.repo),
            "--branch",
            "feat/nested",
            "--worktrees-root",
            str(self.repo / ".worktrees"),
            "--json",
        )
        self.assertNotEqual(nested.returncode, 0)
        self.assertEqual(json.loads(nested.stdout)["error"], "nested_worktree_forbidden")

        for i in range(3):
            ok = self.run_cli("open", "--repo", str(self.repo), "--branch", f"feat/cap-{i}", "--json")
            self.assertEqual(ok.returncode, 0, ok.stdout)
        capped = self.run_cli("open", "--repo", str(self.repo), "--branch", "feat/cap-over", "--json")
        self.assertNotEqual(capped.returncode, 0)
        self.assertEqual(json.loads(capped.stdout)["error"], "worktree_cap_exceeded")

    def test_shrink_converts_full_worktree_and_refuses_dirty_outside_profile(self):
        res = self.run_cli("open", "--repo", str(self.repo), "--branch", "feat/full", "--profile", "full", "--json")
        self.assertEqual(res.returncode, 0, res.stdout)
        wt = Path(json.loads(res.stdout)["path"])
        self.assertTrue((wt / "evidence/heavy.bin").is_file())

        # Untracked file outside default cone must refuse shrink rather than hide/lose changes.
        (wt / "evidence/local_note.txt").write_text("important\n")
        refused = self.run_cli("shrink", "--path", str(wt), "--profile", "default", "--json")
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(json.loads(refused.stdout)["error"], "dirty_outside_profile")
        (wt / "evidence/local_note.txt").unlink()

        shrunk = self.run_cli("shrink", "--path", str(wt), "--profile", "default", "--json")
        self.assertEqual(shrunk.returncode, 0, shrunk.stderr + shrunk.stdout)
        s_data = json.loads(shrunk.stdout)
        self.assertGreater(s_data["savedBytes"], 40000)
        self.assertFalse((wt / "evidence").exists())

    def test_close_refuses_dirty_and_unmerged_then_prune_merged_previews_safely(self):
        # 1. Create a merged detached worktree and an unmerged dirty branch worktree.
        res_m = self.run_cli("open", "--repo", str(self.repo), "--detach", "--slug", "merged-det", "--json")
        self.assertEqual(res_m.returncode, 0, res_m.stdout)
        wt_m = Path(json.loads(res_m.stdout)["path"])

        res_u = self.run_cli("open", "--repo", str(self.repo), "--branch", "feat/wip", "--json")
        self.assertEqual(res_u.returncode, 0, res_u.stdout)
        wt_u = Path(json.loads(res_u.stdout)["path"])
        self.commit("src/wip.py", "wip = True\n", cwd=wt_u)

        unmerged = self.run_cli("close", "--path", str(wt_u), "--json")
        self.assertNotEqual(unmerged.returncode, 0)
        self.assertEqual(json.loads(unmerged.stdout)["error"], "unmerged_commits")

        (wt_m / "src/untracked.py").write_text("x\n")
        dirty = self.run_cli("close", "--path", str(wt_m), "--json")
        self.assertNotEqual(dirty.returncode, 0)
        self.assertEqual(json.loads(dirty.stdout)["error"], "dirty_worktree")
        (wt_m / "src/untracked.py").unlink()

        # prune-merged dry-run preserves unmerged & reports eligible detached only with flag.
        preview = self.run_cli("prune-merged", "--repo", str(self.repo), "--include-detached", "--measure-size", "--json")
        self.assertEqual(preview.returncode, 0, preview.stdout)
        p_data = json.loads(preview.stdout)
        self.assertEqual(p_data["eligibleOrClosedCount"], 1)
        self.assertEqual(p_data["items"][0]["path"], str(wt_m))
        self.assertGreater(p_data["totalLogicalBytes"], 0)
        self.assertLess(p_data["totalLogicalBytes"], 5000)
        self.assertTrue(wt_m.exists())

        applied = self.run_cli("prune-merged", "--repo", str(self.repo), "--include-detached", "--apply", "--json")
        self.assertEqual(applied.returncode, 0, applied.stdout)
        self.assertFalse(wt_m.exists())
        self.assertTrue(wt_u.exists())

    def test_tune_and_audit_report_clean_state_across_workspace(self):
        before = self.run_cli("audit", "--workspace", str(self.workspace), "--json")
        self.assertEqual(before.returncode, 0, before.stdout)
        b_repo = json.loads(before.stdout)["repositories"][0]
        self.assertFalse(b_repo["tuned"])

        # Seed a legacy repo-wide core.fsmonitor to prove tune migrates it to --worktree.
        self.git("config", "--local", "core.fsmonitor", "true")
        tuned = self.run_cli("tune", "--workspace", str(self.workspace), "--json")
        self.assertEqual(tuned.returncode, 0, tuned.stdout)
        t_repo = json.loads(tuned.stdout)["repositories"][0]
        self.assertTrue(t_repo["tuned"])
        self.assertIn("unset:local.core.fsmonitor", t_repo["changed"])
        self.assertEqual(self.git("config", "--worktree", "--get", "core.fsmonitor").strip(), "true")

        after = self.run_cli("audit", "--workspace", str(self.workspace), "--json")
        self.assertEqual(after.returncode, 0, after.stdout)
        a_repo = json.loads(after.stdout)["repositories"][0]
        self.assertTrue(a_repo["tuned"])
        self.assertEqual(a_repo["missingTuneKeys"], [])

    def test_no_fsmonitor_sets_false_while_keeping_untracked_cache(self):
        tuned = self.run_cli("tune", "--repo", str(self.repo), "--no-fsmonitor", "--json")
        self.assertEqual(tuned.returncode, 0, tuned.stderr + tuned.stdout)
        t_repo = json.loads(tuned.stdout)["repositories"][0]
        self.assertTrue(t_repo["tuned"])
        self.assertEqual(self.git("config", "--worktree", "--get", "core.fsmonitor").strip(), "false")
        self.assertEqual(self.git("config", "--local", "--get", "core.untrackedCache").strip(), "true")

        opened = self.run_cli(
            "open", "--repo", str(self.repo), "--branch", "feat/no-fsm", "--no-fsmonitor", "--json"
        )
        self.assertEqual(opened.returncode, 0, opened.stderr + opened.stdout)
        wt = Path(json.loads(opened.stdout)["path"])
        self.assertEqual(self.git("config", "--worktree", "--get", "core.fsmonitor", cwd=wt).strip(), "false")
        self.assertEqual(self.git("config", "--worktree", "--get", "core.untrackedCache", cwd=wt).strip(), "true")

        audited = self.run_cli("audit", "--repo", str(self.repo), "--json")
        self.assertEqual(audited.returncode, 0, audited.stderr + audited.stdout)
        a_repo = json.loads(audited.stdout)["repositories"][0]
        self.assertTrue(a_repo["tuned"])
        self.assertEqual(a_repo["missingTuneKeys"], [])


if __name__ == "__main__":
    unittest.main()
