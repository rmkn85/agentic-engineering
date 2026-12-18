"""Tests for tools/ae_jq.py auto-TSV, smart rounding, bounding, and jq pass-through."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
AE_JQ = TOOLS / "ae_jq.py"
RECALL = TOOLS / "observation-recall.py"


def _real_jq_bin() -> str | None:
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    import toolchain

    info = toolchain.doctor()
    if info.get("ready"):
        cand = Path(info["bin_dir"]) / ("jq.exe" if os.name == "nt" else "jq")
        if cand.is_file():
            return str(cand)
    return None


class AeJqTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.jq_bin = _real_jq_bin()
        if not self.jq_bin:
            self.fail("pinned jq binary unavailable; run toolchain.py prepare")

    def _run(self, *args: str, stdin: str = "", extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "AE_JQ_BIN": self.jq_bin,
            "AE_JQ_LOG_DIR": str(self.root / "logs"),
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, str(AE_JQ), *args],
            input=stdin, capture_output=True, text=True, check=False, env=env, timeout=15,
        )

    def test_map_of_22_col_objects_becomes_compact_rounded_tsv(self):
        states = {}
        for idx, name in enumerate(("S01_vol_bal_63d", "S03_credit_dm", "S04_trend_gap")):
            states[name] = {
                "crisis_id": f"199{idx}_EVT",
                "left_t0_date": "1998-05-01",
                "left_watch_date": "1998-06-16",
                "left_stop_date": "1998-08-27",
                "left_leg_days": 31 + idx,
                "lead_days": 51 + idx,
                "right_t0_date": "2014-01-15",
                "right_t1_date": "2014-02-05",
                "right_leg_days": 14,
                "right_pure_go": idx % 2 == 0,
                "price_corr": 0.834719283746 + idx * 0.01,
                "ind_before_corr": -0.123456789,
                "spy_deg_L": -42.500001,
                "ind_deg_L": -31.25000,
                "angle_gap_L_deg": 11.24999,
                "spy_deg_R": 18.75,
                "ind_deg_R": 22.10004,
                "trend_spy_deg_R": 0.0,
                "trend_ind_deg_R": 5.0,
                "left_avg_fwd_20_80_pct": 12.345678,
                "left_avg_fwd_40_80_pct": 17.603456,
                "right_avg_fwd_20_80_pct": 0.000042,
            }
        data_path = self.root / "stateful_audit.json"
        data_path.write_text(json.dumps({"selected": states}), encoding="utf-8")

        pretty = subprocess.run(
            [self.jq_bin, ".selected", str(data_path)],
            capture_output=True, text=True, check=True,
        ).stdout
        compact = self._run(".selected", str(data_path))
        self.assertEqual(compact.returncode, 0, compact.stderr)
        lines = compact.stdout.strip().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertTrue(lines[0].startswith("key\tcrisis_id\t"))
        self.assertIn("S01_vol_bal_63d\t1990_EVT\t", lines[1])
        self.assertIn("0.8347", lines[1])
        self.assertIn("4.2e-05", lines[1])
        self.assertIn("true", lines[1])
        self.assertLess(len(compact.stdout) * 2.5, len(pretty))

    def test_array_stream_missing_null_and_escaping(self):
        payload = json.dumps([
            {"a": 1, "b": "hi\tthere\nnext", "c": None},
            {"a": 2, "d": True},
        ])
        arr = self._run(".", stdin=payload)
        self.assertEqual(arr.returncode, 0, arr.stderr)
        self.assertEqual(
            arr.stdout,
            "a\tb\tc\td\n1\thi\\tthere\\nnext\tnull\t\n2\t\t\ttrue\n",
        )
        stream = self._run(".[]", stdin=payload)
        self.assertEqual(stream.returncode, 0, stream.stderr)
        self.assertEqual(stream.stdout, arr.stdout)

    def test_single_flat_object_single_map_rounding_and_flags(self):
        obj = json.dumps({"ok": True, "p95": 17.603456, "tiny": 0.000042, "n": 5})
        one = self._run(".", stdin=obj)
        self.assertEqual(one.stdout, "ok=true p95=17.6035 tiny=4.2e-05 n=5\n")

        r2 = self._run("--round", "2", ".", stdin=obj)
        self.assertEqual(r2.stdout, "ok=true p95=17.6 tiny=4.2e-05 n=5\n")

        rnone = self._run("--round", "none", "--json", ".", stdin=obj)
        self.assertEqual(rnone.stdout, '{"ok":true,"p95":17.603456,"tiny":4.2e-05,"n":5}\n')

        single_map = self._run(".", stdin=json.dumps({"S01": {"days": 31, "go": False}}))
        self.assertEqual(single_map.stdout, "S01: days=31 go=false\n")

        raw = self._run("-r", ".name", stdin='{"name":"alpha"}')
        self.assertEqual(raw.stdout, "alpha\n")

        arg_res = self._run("--arg", "k", "v", "{($k): .n}", stdin=obj)
        self.assertEqual(arg_res.stdout, "v=5\n")

        exit_res = self._run("-e", ".missing", stdin=obj)
        self.assertEqual(exit_res.returncode, 1)

    def test_oversized_output_spills_to_recall_compatible_bundle(self):
        rows = [{"id": i, "val": i * 0.123456} for i in range(120)]
        res = self._run("--max-lines", "5", ".", stdin=json.dumps(rows))
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = res.stdout.strip().splitlines()
        self.assertEqual(len(lines), 6)
        self.assertIn("... +116 more lines", lines[-1])
        manifest_path = lines[-1].split("manifest=", 1)[1].rstrip(")")
        recalled = subprocess.run(
            [sys.executable, str(RECALL), manifest_path, "--lines", "1:3"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(recalled.returncode, 0, recalled.stderr)
        self.assertIn("id\tval", recalled.stdout)

    def test_timeout_returns_124(self):
        fake = self.root / "slow_jq"
        fake.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(10)\n", encoding="utf-8")
        fake.chmod(0o755)
        res = self._run("--timeout", "0.3", ".", stdin="{}", extra_env={"AE_JQ_BIN": str(fake)})
        self.assertEqual(res.returncode, 124)
        self.assertIn("TIMEOUT", res.stderr)


if __name__ == "__main__":
    unittest.main()
