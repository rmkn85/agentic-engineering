"""Tests for tools/post_edit_check.py single-file lint feedback and error logging."""
import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import post_edit_check  # noqa: E402


class PostEditCheckTests(unittest.TestCase):
    def test_clean_files_emit_zero_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            py = root / "ok.py"
            py.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
            js = root / "ok.json"
            js.write_text('{"ok": true}\n', encoding="utf-8")
            tm = root / "ok.toml"
            tm.write_text('[a]\nb = 1\n', encoding="utf-8")
            for f in (py, js, tm):
                code, msg = post_edit_check.check_file(root, f)
                self.assertEqual(code, 0, msg)
                self.assertEqual(msg, "")

    def test_catches_bad_json_toml_and_python_syntax(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_json = root / "bad.json"
            bad_json.write_text("{bad", encoding="utf-8")
            c1, m1 = post_edit_check.check_file(root, bad_json)
            self.assertEqual(c1, 1)
            self.assertIn("JSONDecodeError", m1)

            bad_toml = root / "bad.toml"
            bad_toml.write_text("[unclosed\n", encoding="utf-8")
            c2, m2 = post_edit_check.check_file(root, bad_toml)
            self.assertEqual(c2, 1)
            self.assertIn("TOMLDecodeError", m2)

            bad_py = root / "bad.py"
            bad_py.write_text("def f(:\n", encoding="utf-8")
            c3, m3 = post_edit_check.check_file(root, bad_py)
            self.assertEqual(c3, 1)
            self.assertIn("POST_EDIT_LINT", m3)

    def test_venv_ruff_caps_output_and_logs_internal_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vbin = root / ".venv" / "bin"
            vbin.mkdir(parents=True)
            ruff = vbin / "ruff"
            ruff.write_text(
                "#!/usr/bin/env python3\nimport sys\n"
                "if 'crash.py' in sys.argv[-1]:\n"
                "    sys.stderr.write('bad config\\n'); sys.exit(2)\n"
                "for i in range(1, 25):\n"
                "    print(f'{sys.argv[-1]}:{i}:1: E501 line too long')\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            ruff.chmod(ruff.stat().st_mode | stat.S_IEXEC)

            noisy = root / "noisy.py"
            noisy.write_text("x = 1\n", encoding="utf-8")
            code, msg = post_edit_check.check_file(root, noisy, max_lines=5)
            self.assertEqual(code, 1)
            self.assertIn("issues=24", msg)
            self.assertIn("+19 more", msg)

            crash = root / "crash.py"
            crash.write_text("x = 1\n", encoding="utf-8")
            c_err, m_err = post_edit_check.check_file(root, crash)
            self.assertEqual(c_err, 2)
            self.assertIn("HOOK_ERROR", m_err)
            incidents = (root / ".agent-cache" / "hook-incidents.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(incidents), 1)
            self.assertEqual(json.loads(incidents[0])["kind"], "hook_error")

    def test_changed_checks_dirty_and_untracked_files(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
            (root / "clean.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "clean.py"], check=True)
            subprocess.run(
                ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "init"],
                check=True,
            )
            (root / "broken_new.py").write_text("def oops(:\n", encoding="utf-8")
            res = subprocess.run(
                [sys.executable, str(TOOLS / "post_edit_check.py"), "--root", str(root), "--changed"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 1)
            self.assertIn("broken_new.py", res.stdout)

    def test_custom_gd_linter_from_efficiency_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            agent_dir.mkdir()
            linter = root / "fake_gd_lint.py"
            linter.write_text(
                "import sys\n"
                "target = sys.argv[1]\n"
                "if 'bad.gd' in target:\n"
                "    print(f'{target}:1: synthetic gdlint issue')\n"
                "    sys.exit(1)\n",
                encoding="utf-8",
            )
            (agent_dir / "efficiency.json").write_text(
                json.dumps({"post_edit_linters": {".gd": [sys.executable, str(linter), "{file}"]}}),
                encoding="utf-8",
            )
            good_gd = root / "good.gd"
            good_gd.write_text("extends Node\n", encoding="utf-8")
            c_ok, m_ok = post_edit_check.check_file(root, good_gd)
            self.assertEqual(c_ok, 0, m_ok)
            self.assertEqual(m_ok, "")

            bad_gd = root / "bad.gd"
            bad_gd.write_text("extends Node\n", encoding="utf-8")
            c_bad, m_bad = post_edit_check.check_file(root, bad_gd)
            self.assertEqual(c_bad, 1)
            self.assertIn("POST_EDIT_LINT bad.gd issues=1:", m_bad)
            self.assertIn("synthetic gdlint issue", m_bad)


if __name__ == "__main__":
    unittest.main()
