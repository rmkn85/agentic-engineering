"""Tests for tools/ae_jq.py auto-TSV, smart rounding, bounding, and jq pass-through."""
import json
import os
import subprocess
import sys
import tempfile
import time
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
        pid_file = self.root / "child.pid"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import subprocess, sys, time\n"
            f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'])\n"
            f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
            "time.sleep(15)\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        res = self._run("--timeout", "0.4", ".", stdin="{}", extra_env={"AE_JQ_BIN": str(fake)})
        self.assertEqual(res.returncode, 124)
        self.assertIn("TIMEOUT", res.stderr)
        if os.name != "nt" and pid_file.is_file():
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            alive = True
            deadline = time.monotonic() + 1.0
            while alive and time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                    stat_path = Path(f"/proc/{child_pid}/stat")
                    if stat_path.is_file() and stat_path.read_text(encoding="utf-8").split()[2] == "Z":
                        alive = False
                        break
                except (ProcessLookupError, FileNotFoundError):
                    alive = False
                    break
                time.sleep(0.02)
            self.assertFalse(alive, f"orphaned grandchild PID {child_pid} stayed alive")

    def test_review_regressions_compact_flag_arg_values_big_floats_headers_and_bytes(self):
        arr = json.dumps([{"a": 1, "b": 0.123456}, {"a": 2, "b": 3.0}])
        c_out = self._run("-c", ".", stdin=arr)
        self.assertEqual(c_out.stdout, '[{"a":1,"b":0.123456},{"a":2,"b":3.0}]\n')
        c_long = self._run("--compact-output", "-n", "0.1 + 0.2")
        self.assertEqual(c_long.stdout, "0.30000000000000004\n")

        arg_json = self._run("--arg", "k", "--json", "{($k): .a}", stdin='{"a":7}')
        self.assertEqual(arg_json.stdout, "--json=7\n")
        arg_raw = self._run("--arg", "k", "--raw", "{($k): .a}", stdin='{"a":7}')
        self.assertEqual(arg_raw.stdout, "--raw=7\n")
        raw0 = self._run("--raw-output0", ".name", stdin='{"name":"alpha"}')
        self.assertEqual(raw0.stdout, "alpha\x00")

        big = self._run("-n", "1e25")
        self.assertIn("e+", big.stdout)
        self.assertNotIn("905969664", big.stdout)
        big_json = self._run("--json", "-n", '{"big":1e25}')
        self.assertIn("1e+25", big_json.stdout)

        hdr_map = json.dumps({"r1": {"key": "k1", "a\tb": 1}, "r2": {"key": "k2", "a\tb": 2}})
        hdr_out = self._run(".", stdin=hdr_map)
        self.assertTrue(hdr_out.stdout.startswith("_key\tkey\ta\\tb\n"), repr(hdr_out.stdout))

        huge_line = json.dumps({"blob": "x" * 20000})
        s1 = self._run("--max-bytes", "500", ".", stdin=huge_line)
        s2 = self._run("--max-bytes", "500", ".", stdin=huge_line)
        self.assertLessEqual(len(s1.stdout.encode("utf-8")), 500)
        m1 = s1.stdout.strip().splitlines()[-1].split("manifest=", 1)[1].rstrip(")")
        m2 = s2.stdout.strip().splitlines()[-1].split("manifest=", 1)[1].rstrip(")")
        self.assertNotEqual(m1, m2)

        fail_spill = self._run("--max-lines", "2", "-e", ".", stdin=json.dumps([{"a": i} for i in range(10)]))
        self.assertEqual(fail_spill.returncode, 0)
        self.assertEqual(json.loads(Path(fail_spill.stdout.strip().splitlines()[-1].split("manifest=", 1)[1].rstrip(")")).read_text())["exit_code"], 0)
        fake_fail = self.root / "fail_jq"
        fake_fail.write_text("#!/usr/bin/env python3\nimport sys\nprint('\\n'.join(f'line-{i}' for i in range(10)))\nsys.exit(3)\n", encoding="utf-8")
        fake_fail.chmod(0o755)
        f_res = self._run("--max-lines", "2", "-r", ".", stdin="{}", extra_env={"AE_JQ_BIN": str(fake_fail)})
        self.assertEqual(f_res.returncode, 3)
        fm = json.loads(Path(f_res.stdout.strip().splitlines()[-1].split("manifest=", 1)[1].rstrip(")")).read_text())
        self.assertEqual(fm["status"], "FAIL")
        self.assertEqual(fm["exit_code"], 3)


if __name__ == "__main__":
    unittest.main()
