import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location("inventory", Path(__file__).resolve().parents[1] / "lifecycle_inventory.py")
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.root / "source.py").write_text("value = 1\n")
        (self.root / ".gitignore").write_text("scratch/\n")
        self.git("add", ".")
        self.git("commit", "-m", "fixture")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], stderr=subprocess.DEVNULL)

    def test_read_only_inventory_keeps_tracked_and_untracked_work(self):
        (self.root / "source.py").write_text("value = 2\n")
        (self.root / "draft.txt").write_text("unique")
        before = self.git("status", "--porcelain")
        result = module.inventory(self.root, ["source.py", "draft.txt", "scratch/free"], consumers=["fixture client"])
        self.assertEqual([r["state"] for r in result["cleanup_preview"]], ["protected", "protected", "needs_owner_review"])
        self.assertEqual(result["declared_consumers"], ["fixture client"])
        self.assertEqual(before, self.git("status", "--porcelain"))
        self.assertEqual((self.root / "draft.txt").read_text(), "unique")

    def test_parent_and_child_of_active_or_pin_are_protected(self):
        result = module.inventory(self.root, ["scratch", "scratch/job/log", "scratch/pinned"],
                                  active=["scratch/job"], pinned=["scratch/pinned/data"])
        self.assertTrue(all(r["state"] == "protected" for r in result["cleanup_preview"]))

    def test_reject_traversal_and_git_metadata(self):
        for path in ("../escape", "/tmp", ".git", "a//b", "a/./b", "a\\b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                module.inventory(self.root, [path])

    def test_symlink_cleanup_candidate_is_protected(self):
        (self.root / "scratch").mkdir()
        try:
            (self.root / "scratch/link").symlink_to(self.root.parent, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        result = module.inventory(self.root, ["scratch/link/elsewhere"])
        self.assertIn("symlink", result["cleanup_preview"][0]["reasons"])

    def test_missing_tracked_file_is_reported_not_removed_from_inventory(self):
        (self.root / "source.py").unlink()
        result = module.inventory(self.root)
        row = next(r for r in result["tracked"] if r["path"] == "source.py")
        self.assertEqual(row["state"], "missing")
        self.assertIsNone(row["working_bytes"])

    def test_unborn_repository_inventory_preserves_staged_work(self):
        self.git("checkout", "--orphan", "fresh")
        result = module.inventory(self.root, ["source.py"])
        self.assertIn("source.py", result["dirty"])
        self.assertEqual(result["cleanup_preview"][0]["state"], "protected")

    def test_consumer_evidence_must_exist_and_be_tracked(self):
        result = module.inventory(self.root, consumer_paths=["source.py"])
        self.assertEqual(result["consumer_evidence"][0]["path"], "source.py")
        self.assertEqual(len(result["consumer_evidence"][0]["sha256"]), 64)
        for path in ("missing.py", "../source.py"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                module.inventory(self.root, consumer_paths=[path])
