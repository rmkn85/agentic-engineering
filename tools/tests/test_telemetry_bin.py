"""Tests for tools/telemetry_bin.py ATB1 binary format, assertions, diff, and slice."""
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "telemetry_bin.py"


class TelemetryBinTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def run_cli(self, *args, stdin_text=None):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            input=stdin_text, capture_output=True, text=True, check=False,
        )

    def test_write_json_object_and_compresses_cleanly(self):
        payload = {
            "meta": {"suite": "frame-step", "run": 1},
            "phases": [
                {"label": "cold", "samples": {"sim_step_ms": [24.0, 12.0, 10.0], "gpu_ms": [5.0, 4.5, 4.2]}},
                {"label": "warm", "samples": {"sim_step_ms": [4.0 + (i % 5) * 0.5 for i in range(200)], "gpu_ms": [3.2] * 200}},
            ],
        }
        src = self.root / "run.json"
        src.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        out = self.root / "run.atb"
        res = self.run_cli("write", "--out", str(out), "--input", str(src))
        self.assertEqual(res.returncode, 0, res.stderr)
        line = res.stdout.strip()
        self.assertTrue(line.startswith("ATB_OK "), line)
        self.assertIn("samples=406 ", line)
        raw = out.read_bytes()
        self.assertEqual(raw[:4], b"ATB1")
        hlen = struct.unpack_from("<I", raw, 4)[0]
        header = json.loads(raw[8 : 8 + hlen].decode("utf-8"))
        self.assertEqual(header["phases"], ["cold", "warm"])
        self.assertEqual(header["metrics"], ["sim_step_ms", "gpu_ms"])
        self.assertLess(len(raw), src.stat().st_size)

    def test_write_ndjson_from_stdin_and_summarize_pass(self):
        ndjson = "\n".join([
            json.dumps({"phase": "warm", "frame_ms": 8.0, "sim_ms": 2.0}),
            json.dumps({"phase": "warm", "frame_ms": 10.0, "sim_ms": 3.0}),
            json.dumps({"phase": "warm", "frame_ms": 12.0, "sim_ms": 4.0}),
            json.dumps({"phase": "warm", "frame_ms": 14.0, "sim_ms": 5.0}),
        ])
        out = self.root / "stdin.atb"
        wres = self.run_cli("write", "--out", str(out), stdin_text=ndjson)
        self.assertEqual(wres.returncode, 0, wres.stderr)
        self.assertIn("samples=8 ", wres.stdout)

        sres = self.run_cli("summarize", str(out), "--assert", "frame_ms:p95<=16.6", "--assert", "sim_ms:max<=5.0")
        self.assertEqual(sres.returncode, 0, sres.stderr)
        self.assertIn("phase\tmetric\tcount\tp50\tp95\tmax\tmean", sres.stdout)
        self.assertIn("warm\tframe_ms\t4\t11.00\t13.70\t14.00\t11.00", sres.stdout)
        self.assertIn("TELEMETRY_PASS checks=2", sres.stdout)

    def test_summarize_assertion_failure_exits_one(self):
        payload = {"meta": {}, "phases": [{"label": "warm", "samples": {"sim_ms": [5.0, 12.0, 22.5]}}]}
        out = self.root / "fail.atb"
        self.assertEqual(self.run_cli("write", "--out", str(out), stdin_text=json.dumps(payload)).returncode, 0)
        res = self.run_cli("summarize", str(out), "--assert", "warm.sim_ms:p95<=16.6")
        self.assertEqual(res.returncode, 1)
        self.assertIn("TELEMETRY_FAIL", res.stdout)

    def test_corrupt_checksum_or_truncated_exits_two(self):
        payload = {"meta": {}, "phases": [{"label": "warm", "samples": {"sim_ms": [5.0, 6.0]}}]}
        out = self.root / "corrupt.atb"
        self.assertEqual(self.run_cli("write", "--out", str(out), stdin_text=json.dumps(payload)).returncode, 0)
        raw = bytearray(out.read_bytes())
        raw[10] ^= 0xFF
        out.write_bytes(bytes(raw))
        res = self.run_cli("summarize", str(out))
        self.assertEqual(res.returncode, 2)
        self.assertIn("SHA-256 footer mismatch", res.stderr)

        trunc = self.root / "trunc.atb"
        trunc.write_bytes(b"ATB1\x05\x00\x00\x00{}")
        self.assertEqual(self.run_cli("summarize", str(trunc)).returncode, 2)

    def test_diff_highlights_regressions_and_improvements(self):
        base_p = {"meta": {}, "phases": [{"label": "warm", "samples": {"sim_ms": [5.0] * 10, "gpu_ms": [10.0] * 10}}]}
        cand_p = {"meta": {}, "phases": [{"label": "warm", "samples": {"sim_ms": [8.0] * 10, "gpu_ms": [6.0] * 10}}]}
        base_atb = self.root / "base.atb"
        cand_atb = self.root / "cand.atb"
        self.assertEqual(self.run_cli("write", "--out", str(base_atb), stdin_text=json.dumps(base_p)).returncode, 0)
        self.assertEqual(self.run_cli("write", "--out", str(cand_atb), stdin_text=json.dumps(cand_p)).returncode, 0)
        res = self.run_cli("diff", str(base_atb), str(cand_atb), "--regression-pct", "10")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("warm\tsim_ms\t5.00\t8.00\t+60.00%\t5.00\t8.00\t+60.00%\tREGRESSION", res.stdout)
        self.assertIn("warm\tgpu_ms\t10.00\t6.00\t-40.00%\t10.00\t6.00\t-40.00%\tIMPROVED", res.stdout)
        self.assertIn("DIFF_OK regressions=1", res.stdout)

    def test_slice_returns_exact_outlier_indices_and_respects_limit(self):
        samples = [4.0, 18.25, 5.0, 21.5, 6.0, 30.0]
        payload = {"meta": {}, "phases": [{"label": "warm", "samples": {"sim_ms": samples}}]}
        out = self.root / "slice.atb"
        self.assertEqual(self.run_cli("write", "--out", str(out), stdin_text=json.dumps(payload)).returncode, 0)
        res = self.run_cli("slice", str(out), "--phase", "warm", "--metric", "sim_ms", "--above", "16.6", "--limit", "2")
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = res.stdout.strip().splitlines()
        self.assertEqual(lines, ["index\tvalue", "1\t18.25", "3\t21.5", "+1 more"])

    def test_missing_metric_or_phase_and_corrupt_diff_slice_exit_codes(self):
        payload = {"meta": {}, "phases": [{"label": "warm", "samples": {"sim_ms": [5.0]}}]}
        out = self.root / "one.atb"
        self.assertEqual(self.run_cli("write", "--out", str(out), stdin_text=json.dumps(payload)).returncode, 0)
        self.assertEqual(self.run_cli("summarize", str(out), "--assert", "absent_metric:p95<=10").returncode, 1)
        self.assertEqual(self.run_cli("slice", str(out), "--phase", "cold", "--metric", "sim_ms", "--above", "1").returncode, 1)
        bad = self.root / "bad.atb"
        bad.write_bytes(b"NOT_ATB1_PAYLOAD")
        self.assertEqual(self.run_cli("diff", str(out), str(bad)).returncode, 2)
        self.assertEqual(self.run_cli("slice", str(bad), "--phase", "warm", "--metric", "sim_ms", "--above", "1").returncode, 2)


if __name__ == "__main__":
    unittest.main()
