"""Tests for tools/compact_probe.py dir, media, and run subcommands."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1]
TOOL = TOOLS / "compact_probe.py"
RECALL = TOOLS / "observation-recall.py"


class CompactProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def run_cli(self, *args, env=None):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            env=env, capture_output=True, text=True, check=False,
        )

    def test_dir_emits_compact_tsv_and_truncates_with_footer(self):
        target = self.root / "items"
        target.mkdir()
        (target / "sub").mkdir()
        for i in range(5):
            (target / f"f{i}.txt").write_bytes(b"x" * (i + 1))
        res = self.run_cli("dir", str(target), "--glob", "*.txt", "--max", "3")
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = res.stdout.strip().splitlines()
        self.assertEqual(lines, ["f0.txt\t1", "f1.txt\t2", "f2.txt\t3", "+2 more"])

        all_res = self.run_cli("dir", str(target), "--max", "10")
        self.assertIn("sub/\t0", all_res.stdout)
        self.assertEqual(self.run_cli("dir", str(self.root / "missing")).returncode, 1)

    def _install_fake_ffprobe(self, output_map: dict[str, str]) -> dict[str, str]:
        bin_dir = self.root / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        script = bin_dir / "ffprobe"
        mapping_json = json.dumps(output_map)
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"MAP = json.loads({mapping_json!r})\n"
            "target = sys.argv[-1]\n"
            "row = MAP.get(target)\n"
            "if row is None:\n"
            "    sys.stderr.write('probe error\\n')\n"
            "    sys.exit(1)\n"
            "print(row)\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        return {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}

    def test_media_verifies_invariants_and_formats_one_line_verdict(self):
        clip_ok = self.root / "opening.mp4"
        clip_ok.write_bytes(b"0" * (2 * 1_048_576))
        clip_bad = self.root / "short.mp4"
        clip_bad.write_bytes(b"1" * 2048)
        env = self._install_fake_ffprobe({
            str(clip_ok): "h264,1280,720,14.200",
            str(clip_bad): "vp9,640,360,0.400",
        })
        ok_res = self.run_cli(
            "media", str(clip_ok), "--expect-codec", "h264", "--min-duration", "1.0", "--expect-size", "1280x720",
            env=env,
        )
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr)
        self.assertEqual(ok_res.stdout.strip(), "OK opening.mp4 1280x720 h264 14.2s 2.0MB")

        fail_res = self.run_cli(
            "media", str(clip_ok), str(clip_bad), "--expect-codec", "h264", "--min-duration", "1.0",
            env=env,
        )
        self.assertEqual(fail_res.returncode, 1)
        lines = fail_res.stdout.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("OK opening.mp4"))
        self.assertEqual(lines[1], "FAIL short.mp4 reason=codec:vp9!=h264")

    def test_media_detects_duration_and_size_failures(self):
        clip = self.root / "tiny.mp4"
        clip.write_bytes(b"x" * 1024)
        env = self._install_fake_ffprobe({str(clip): "h264,640,480,0.500"})
        res_dur = self.run_cli("media", str(clip), "--min-duration", "1.0", env=env)
        self.assertEqual(res_dur.returncode, 1)
        self.assertIn("reason=duration:0.5s<1.0", res_dur.stdout)
        res_sz = self.run_cli("media", str(clip), "--expect-size", "1280x720", env=env)
        self.assertEqual(res_sz.returncode, 1)
        self.assertIn("reason=size:640x480!=1280x720", res_sz.stdout)

    def test_run_writes_recall_compatible_log_and_checks_regexes(self):
        log_dir = self.root / "logs"
        ok_res = self.run_cli(
            "run", "--log-dir", str(log_dir),
            "--expect-match", r"READY ticks=10",
            "--forbid-match", r"FATAL",
            "--", sys.executable, "-c",
            "print('BANNER init'); print('READY ticks=10'); print('all good')",
        )
        self.assertEqual(ok_res.returncode, 0, ok_res.stderr)
        line = ok_res.stdout.strip()
        self.assertTrue(line.startswith("PASS code=0 "), line)
        self.assertIn("checks=ok ", line)
        log_path = Path(line.split("log=", 1)[1])
        manifest_path = log_path.parent / "manifest.json"
        self.assertTrue(manifest_path.is_file())
        recalled = subprocess.run(
            [sys.executable, str(RECALL), str(manifest_path), "--find", "READY"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(recalled.returncode, 0, recalled.stderr)
        self.assertEqual(recalled.stdout, "2:READY ticks=10\n")

    def test_run_strips_boilerplate_from_failure_excerpt_and_fails_on_forbid(self):
        log_dir = self.root / "logs"
        res = self.run_cli(
            "run", "--log-dir", str(log_dir),
            "--expect-match", r"DONE",
            "--forbid-match", r"ERROR:",
            "--strip-regex", r"^GPU_BANNER|^ENGINE_VER",
            "--", sys.executable, "-c",
            "print('ENGINE_VER 1.0'); print('GPU_BANNER adapter=0'); print('ERROR: shader failed'); print('DONE')",
        )
        self.assertEqual(res.returncode, 1)
        line = res.stdout.strip()
        self.assertTrue(line.startswith("FAIL code=0 "), line)
        self.assertIn("checks=fail ", line)
        log_path = Path(line.split("log=", 1)[1])
        manifest_path = log_path.parent / "manifest.json"
        excerpt = log_path.parent / "failure-excerpt.log"
        self.assertTrue(excerpt.is_file())
        excerpt_text = excerpt.read_text(encoding="utf-8")
        self.assertNotIn("ENGINE_VER", excerpt_text)
        self.assertNotIn("GPU_BANNER", excerpt_text)
        self.assertIn("ERROR: shader failed", excerpt_text)

        recalled = subprocess.run(
            [sys.executable, str(RECALL), str(manifest_path), "--artifact", "failure-excerpt", "--lines", "1:5"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(recalled.returncode, 0, recalled.stderr)
        self.assertEqual(recalled.stdout, excerpt_text)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["evidence"][-1]["sha256"], hashlib.sha256(log_path.read_bytes()).hexdigest())

    def test_run_missing_expect_match_exits_one_and_preserves_nonzero_exit(self):
        log_dir = self.root / "logs"
        miss = self.run_cli(
            "run", "--log-dir", str(log_dir), "--expect-match", "NEEDED", "--",
            sys.executable, "-c", "print('other')",
        )
        self.assertEqual(miss.returncode, 1)
        self.assertIn("FAIL code=0 ", miss.stdout)
        self.assertIn("checks=fail ", miss.stdout)

        nonzero = self.run_cli(
            "run", "--log-dir", str(log_dir), "--",
            sys.executable, "-c", "import sys; print('boom'); sys.exit(7)",
        )
        self.assertEqual(nonzero.returncode, 7)
        self.assertIn("FAIL code=7 ", nonzero.stdout)

    def test_media_missing_file_and_missing_ffprobe_report_fail(self):
        missing = self.root / "absent.mp4"
        res_missing = self.run_cli("media", str(missing))
        self.assertEqual(res_missing.returncode, 1)
        self.assertEqual(res_missing.stdout.strip(), "FAIL absent.mp4 reason=missing_file")

        present = self.root / "present.mp4"
        present.write_bytes(b"data")
        empty_path_env = {**os.environ, "PATH": str(self.root / "empty_bin")}
        (self.root / "empty_bin").mkdir()
        res_noprobe = self.run_cli("media", str(present), env=empty_path_env)
        self.assertEqual(res_noprobe.returncode, 1)
        self.assertEqual(res_noprobe.stdout.strip(), "FAIL present.mp4 reason=ffprobe_not_found")

    def test_run_enforces_finite_timeout_and_records_timeout(self):
        log_dir = self.root / "logs"
        res = self.run_cli(
            "run", "--log-dir", str(log_dir), "--timeout", "0.5", "--",
            sys.executable, "-c", "import time; time.sleep(10)",
        )
        self.assertEqual(res.returncode, 124)
        self.assertIn("FAIL code=124 timeout_s=0.5 ", res.stdout)
        log_path = Path(res.stdout.split("log=", 1)[1].strip())
        self.assertIn("TIMEOUT after 0.5s", log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
