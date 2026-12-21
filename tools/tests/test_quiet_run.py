import errno
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

QUIET_RUN = Path(__file__).resolve().parents[1] / "quiet-run"
QUIET_RUN_PY = Path(__file__).resolve().parents[1] / "quiet_run.py"
TOOLS_DIR = Path(__file__).resolve().parents[1]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
import quiet_run


class QuietRunTests(unittest.TestCase):
    def test_process_success_does_not_accept_defective_product(self):
        for exit_code, output in [(0, "PRODUCT FAILED"), (0, "PRODUCT PASSED"), (7, "PRODUCT PASSED")]:
            with self.subTest(exit_code=exit_code, output=output), tempfile.TemporaryDirectory() as root:
                result = subprocess.run(
                    [str(QUIET_RUN), "--", sys.executable, "-c",
                     "import sys; print(sys.argv[1]); sys.exit(int(sys.argv[2]))", output, str(exit_code)],
                    env={**os.environ, "QUIET_RUN_LOG_DIR": root}, capture_output=True, text=True,
                    check=False)
                self.assertEqual(result.returncode, exit_code, result.stderr)
                status = "PASS" if exit_code == 0 else "FAIL"
                self.assertTrue(result.stdout.startswith(status + " code="))
                self.assertIn("scope=process-exit substantive_verdict=unassessed", result.stdout)
                path = next(Path(root).glob("*/manifest.json"))
                manifest = json.loads(path.read_text())
                self.assertEqual(manifest["status"], status)
                self.assertEqual(manifest["status_scope"], "process-exit")
                self.assertEqual(manifest["substantive_verdict"], "unassessed")
                log = path.parent / "full.log"
                self.assertEqual(log.read_text(), output + "\n")
                self.assertEqual(manifest["evidence"][-1]["sha256"], hashlib.sha256(log.read_bytes()).hexdigest())
                self.assertEqual((path.parent / "failure-excerpt.log").exists(), exit_code != 0)

    def test_passthrough_inlines_small_output_and_spills_oversized_output(self):
        with tempfile.TemporaryDirectory() as root:
            small = subprocess.run(
                [str(QUIET_RUN), "--passthrough", "--", sys.executable, "-c",
                 "print('line-1\\nline-2')"],
                env={**os.environ, "QUIET_RUN_LOG_DIR": root}, capture_output=True, text=True, check=False,
            )
            self.assertEqual(small.returncode, 0, small.stderr)
            self.assertEqual(small.stdout, "line-1\nline-2\n")

            large = subprocess.run(
                [str(QUIET_RUN), "--passthrough", "--", sys.executable, "-c",
                 "print('\\n'.join(f'row-{i}' for i in range(25)))"],
                env={**os.environ, "QUIET_RUN_LOG_DIR": root}, capture_output=True, text=True, check=False,
            )
            self.assertEqual(large.returncode, 0, large.stderr)
            self.assertTrue(large.stdout.startswith("PASS code=0"))
            self.assertNotIn("row-0", large.stdout)
            self.assertIn("log_lines=25", large.stdout)

    def test_finite_timeout_terminates_hung_command_with_124_and_manifest(self):
        with tempfile.TemporaryDirectory() as root:
            res = subprocess.run(
                [str(QUIET_RUN), "--timeout", "1", "--", sys.executable, "-c", "import time; time.sleep(10)"],
                env={**os.environ, "QUIET_RUN_LOG_DIR": root}, capture_output=True, text=True, check=False, timeout=15,
            )
            self.assertEqual(res.returncode, 124, res.stderr)
            self.assertTrue(res.stdout.startswith("FAIL code=124 timeout_s=1"))
            manifest = json.loads(next(Path(root).glob("*/manifest.json")).read_text())
            self.assertEqual(manifest["timeout_s"], 1)
            log_text = next(Path(root).glob("*/full.log")).read_text()
            self.assertIn("TIMEOUT after 1s", log_text)

    def test_direct_python_runner_and_cross_platform_elapsed_ms(self):
        with tempfile.TemporaryDirectory() as root:
            res = subprocess.run(
                [sys.executable, str(QUIET_RUN_PY), "--", sys.executable, "-c", "print('ok')"],
                env={**os.environ, "QUIET_RUN_LOG_DIR": root}, capture_output=True, text=True, check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(res.stdout.startswith("PASS code=0 elapsed_ms="), res.stdout)
            manifest = json.loads(next(Path(root).glob("*/manifest.json")).read_text())
            self.assertIsInstance(manifest["elapsed_ms"], int)
            self.assertGreaterEqual(manifest["elapsed_ms"], 0)

    def test_missing_excerpt_self_check_logs_tool_defect(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_file = root / "full.log"
            excerpt_file = root / "failure-excerpt.log"
            log_file.write_text("boom\n", encoding="utf-8")
            excerpt_file.write_bytes(b"")
            ok = quiet_run._check_excerpt_invariant(1, log_file.stat().st_size, excerpt_file, log_file, root=root)
            self.assertFalse(ok)
            incidents = root / ".agent-cache" / "hook-incidents.jsonl"
            self.assertTrue(incidents.is_file())
            row = json.loads(incidents.read_text(encoding="utf-8").strip())
            self.assertEqual(row["kind"], "tool_defect")
            self.assertEqual(row["tool"], "quiet-run")
            self.assertEqual(row["symptom"], "missing-output")

    def test_readonly_log_dir_falls_back_to_tempdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            ro_dir = Path(tmp) / "readonly-logs"
            orig_mkdir = Path.mkdir
            called_fallback = []

            def fake_mkdir(self, mode=0o777, parents=False, exist_ok=False):
                if str(self).startswith(str(ro_dir)):
                    raise OSError(errno.EROFS, "Read-only file system")
                called_fallback.append(str(self))
                return orig_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

            with (
                mock.patch.dict(os.environ, {"QUIET_RUN_LOG_DIR": str(ro_dir)}),
                mock.patch.object(Path, "mkdir", fake_mkdir),
            ):
                code = quiet_run.main(["--", sys.executable, "-c", "print('fallback-ok')"])
            self.assertEqual(code, 0)
            self.assertTrue(any("quiet-run-logs" in p for p in called_fallback))


if __name__ == "__main__":
    unittest.main()
