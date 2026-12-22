"""The skills are the product a consuming repository loads; keep them loadable, short and portable."""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILLS = sorted((ROOT / "skills").glob("*/SKILL.md"))
# Only host-CLI-facing skills may name host CLIs; no skill may hardcode model names.
VENDOR_SCOPED = {"validating-by-blind-review"}
VENDOR = re.compile(r"\b(Luna|Sol|Terra|Astra|Ultra|Codex|Claude|Haiku|Sonnet|Opus|GPT)\b")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def header(path):
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    return dict(line.split(": ", 1) for line in text.split("---", 2)[1].strip().splitlines())


class SkillTests(unittest.TestCase):
    def test_every_skill_is_discoverable_by_name_and_trigger(self):
        self.assertGreaterEqual(len(SKILLS), 13)
        for path in SKILLS:
            with self.subTest(skill=path.parent.name):
                meta = header(path)
                self.assertEqual(meta["name"], path.parent.name)
                self.assertGreaterEqual(len(meta["description"].split()), 8)
                self.assertLessEqual(len(meta["description"]), 1024)

    def test_general_skills_name_no_vendor_or_model(self):
        for path in SKILLS:
            if path.parent.name in VENDOR_SCOPED:
                continue
            with self.subTest(skill=path.parent.name):
                self.assertEqual(VENDOR.findall(path.read_text(encoding="utf-8")), [])

    def test_entry_skill_stays_one_page(self):
        words = len((ROOT / "skills/efficient-execution/SKILL.md").read_text(encoding="utf-8").split())
        self.assertLessEqual(words, 600)

    def test_entry_skill_routes_delegation_to_the_worker_skill(self):
        entry = (ROOT / "skills/efficient-execution/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("(../orchestrating-workers/SKILL.md)", entry)
        self.assertNotIn("local-codex", entry)
        worker = (ROOT / "skills/orchestrating-workers/SKILL.md").read_text(encoding="utf-8")
        # The owner's spending exception moved with the routing step; it must not be lost.
        self.assertIn(
            "Never use an allowance-exhaustion mode unless the current owner instruction explicitly says",
            worker,
        )

    def test_skill_links_resolve_inside_the_checkout(self):
        for path in SKILLS:
            for target in LINK.findall(path.read_text(encoding="utf-8")):
                if "://" in target:
                    continue
                with self.subTest(skill=path.parent.name, link=target):
                    resolved = (path.parent / target).resolve()
                    self.assertTrue(resolved.exists(), target)
                    self.assertTrue(resolved.is_relative_to(ROOT), target)

    def test_plugin_manifest_matches_the_default_skills_layout(self):
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
        self.assertRegex(plugin["name"], r"^[a-z0-9-]+$")
        self.assertRegex(plugin["version"], r"^\d+\.\d+\.\d+$")
        # Skills sit in the default plugin location, so the manifest needs no path field.
        self.assertNotIn("skills", plugin)
        self.assertTrue(SKILLS and all(s.parent.parent == ROOT / "skills" for s in SKILLS))
        market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
        entry = next(p for p in market["plugins"] if p["name"] == plugin["name"])
        self.assertEqual((ROOT / entry["source"]).resolve(), ROOT)


class QuietRunUsageTests(unittest.TestCase):
    QUIET_RUN = ROOT / "tools/quiet-run"

    def run_tool(self, root, *args):
        return subprocess.run([str(self.QUIET_RUN), *args], env={**os.environ, "QUIET_RUN_LOG_DIR": root},
                              capture_output=True, text=True, check=False)

    def test_help_prints_usage_and_runs_nothing(self):
        for flag in ("--help", "-h"):
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as root:
                result = self.run_tool(root, flag)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(result.stdout.startswith("usage: quiet-run -- command"))
                self.assertEqual(list(Path(root).iterdir()), [])

    def test_dash_leading_or_long_command_names_get_a_bounded_bundle(self):
        with tempfile.TemporaryDirectory() as root:
            result = self.run_tool(root, "--", "--no-such-command-" + "x" * 300)
            self.assertEqual(result.returncode, 127, result.stderr)
            self.assertTrue(result.stdout.startswith("FAIL code=127"), result.stdout + result.stderr)
            bundles = [p for p in Path(root).iterdir() if p.is_dir()]
            self.assertEqual(len(bundles), 1, bundles)
            bundle = bundles[0]
            self.assertLess(len(bundle.name), 100)
            self.assertTrue((bundle / "manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
