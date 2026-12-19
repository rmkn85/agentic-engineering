"""Tests for tools/repo_card.py entrypoint and lint-cap extraction."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import repo_card  # noqa: E402


class RepoCardTests(unittest.TestCase):
    def test_extracts_entrypoints_and_lint_caps_compactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Makefile").write_text(".PHONY: resume check test\nresume:\n\t@echo ok\ncheck:\n\tpytest\n", encoding="utf-8")
            (root / "package.json").write_text(json.dumps({"scripts": {"lint": "eslint .", "build": "tsc"}}), encoding="utf-8")
            (root / "pyproject.toml").write_text(
                '[project]\nname = "sample"\n[project.scripts]\nsample-cli = "sample:main"\n'
                '[tool.ruff]\nline-length = 100\n'
                '[tool.ruff.lint.mccabe]\nmax-complexity = 10\n'
                '[tool.ruff.lint.pylint]\nmax-branches = 10\nmax-locals = 15\nmax-args = 8\n'
                '[tool.pytest.ini_options]\naddopts = "-q --no-header --tb=short"\nfilterwarnings = ["ignore::DeprecationWarning"]\n',
                encoding="utf-8",
            )
            (root / "project.godot").write_text("[application]\n", encoding="utf-8")
            (root / "gdlintrc").write_text("max-line-length: 100\nmax-file-lines: 900\n", encoding="utf-8")
            (root / "clippy.toml").write_text("cognitive-complexity-threshold = 12\n", encoding="utf-8")

            card = repo_card.build_card(root)
            self.assertEqual(card["entrypoints"]["make"][:2], ["resume", "check"])
            self.assertEqual(card["entrypoints"]["npm"], ["build", "lint"])
            self.assertEqual(card["entrypoints"]["pyproject_scripts"], ["sample-cli"])
            caps_joined = " | ".join(card["lint_caps"])
            self.assertIn("C901<=10", caps_joined)
            self.assertIn("PLR0912<=10", caps_joined)
            self.assertIn("PLR0914<=15", caps_joined)
            self.assertIn("PLR0913<=8", caps_joined)
            self.assertIn('addopts="-q --no-header --tb=short"', caps_joined)
            self.assertIn("filterwarnings=1", caps_joined)
            self.assertIn("gdlint(line<=100 file<=900)", caps_joined)
            self.assertIn("clippy(cognitive-complexity-threshold=12)", caps_joined)

            rendered = repo_card.format_card(card)
            lines = rendered.splitlines()
            self.assertLessEqual(len(lines), 16)
            self.assertTrue(lines[0].startswith("RUNTIME_CARD "))

    def test_ignores_parent_gdlintrc_for_non_godot_repos(self):
        with tempfile.TemporaryDirectory() as tmp:
            outer = Path(tmp)
            (outer / "gdlintrc").write_text("max-line-length: 100\n", encoding="utf-8")
            inner = outer / "service"
            inner.mkdir()
            card = repo_card.build_card(inner)
            self.assertEqual(card["lint_caps"], [])

    def test_cli_json_mode(self):
        res = subprocess.run([sys.executable, str(TOOLS / "repo_card.py"), "--root", str(TOOLS.parent), "--json"],
                             capture_output=True, text=True, check=True)
        parsed = json.loads(res.stdout)
        self.assertEqual(parsed["repo"], TOOLS.parent.name)
        self.assertIn("check", parsed["entrypoints"]["make"])

    def test_windows_formatting_and_feedback_loop_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            card = repo_card.build_card(Path(tmp))
            rendered = repo_card.format_card(card, platform_name="win32")
            self.assertIn("/ae-graph.cmd", rendered)
            self.assertIn("/quiet-run.cmd", rendered)
            self.assertIn("python ", rendered)
            self.assertIn("tool_feedback.py", rendered)

    def test_central_defects_shown_only_for_ae_root(self):
        import tool_feedback

        with tempfile.TemporaryDirectory() as tmp_ae, tempfile.TemporaryDirectory() as tmp_other:
            ae = Path(tmp_ae)
            (ae / "tools").mkdir()
            other = Path(tmp_other)
            tool_feedback.record_tool_defect(other, "ae-graph", "missing-symbol", "missed", ext=".py", error_kind="zero_declarations", ae_root=ae)

            ae_card = repo_card.build_card(ae, ae_root=ae)
            self.assertEqual(ae_card["central_defects"], 1)
            self.assertIn("DEFECTS: central=1", repo_card.format_card(ae_card))

            other_card = repo_card.build_card(other, ae_root=ae)
            self.assertEqual(other_card["central_defects"], 0)
            self.assertNotIn("DEFECTS: central=", repo_card.format_card(other_card))


if __name__ == "__main__":
    unittest.main()
