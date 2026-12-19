"""Tests for tools/symbol_index.py incremental indexing and multi-language extraction."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TOOL = Path(__file__).resolve().parents[1] / "symbol_index.py"
SPEC = importlib.util.spec_from_file_location("symbol_index", TOOL)
symbol_index = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(symbol_index)


class SymbolIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.write("app.py", (
            "import os\n"
            "MAX_ITEMS = 10\n"
            "class Engine:\n"
            "    def step(self, dt):\n"
            "        return os.getenv('APP_MODE', 'fast')\n"
            "def run_main():\n"
            "    return os.environ['APP_PORT']\n"
        ))
        self.write("actor.gd", (
            "class_name UnitActor\n"
            "signal damaged(amount)\n"
            "const DEFAULT_SPEED = 4.5\n"
            "@export var max_health: int = 100\n"
            "func move_step(delta):\n"
            "    return OS.get_environment('ACTOR_PROFILE')\n"
        ))
        self.write("worker.mjs", (
            "export const API_VERSION = 2;\n"
            "export class JobRunner {\n"
            "  async execute(task) {\n"
            "    return process.env.RUNNER_TOKEN;\n"
            "  }\n"
            "}\n"
            "export function bootWorker(cfg) {\n"
            "  return process.env['WORKER_QUEUE'];\n"
            "}\n"
            "const helperFn = (x) => x + 1;\n"
        ))
        self.write("run.sh", (
            "#!/usr/bin/env bash\n"
            "DEFAULT_OUT=\"${APP_OUT_DIR:-/tmp/out}\"\n"
            "launch_job() {\n"
            "  echo \"$DEFAULT_OUT\"\n"
            "}\n"
        ))
        self.write("Makefile", (
            ".PHONY: all check \\\n"
            "  clean\n"
            "all: check\n"
            "check:\n"
            "\tpython3 -m unittest\n"
            "clean:\n"
            "\trm -rf build\n"
        ))
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "init")

    def write(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            capture_output=True, text=True, check=False,
        )

    def test_build_indexes_all_languages_and_reports_one_line_verdict(self):
        res = self.run_cli("build", "--repo", str(self.repo))
        self.assertEqual(res.returncode, 0, res.stderr)
        line = res.stdout.strip()
        self.assertTrue(line.startswith("INDEX_OK "), line)
        self.assertIn("files=5 ", line)
        self.assertIn("updated=5 cached=0", line)
        self.assertTrue((self.repo / ".agent-cache/symbol-index.sqlite").is_file())

    def test_incremental_rebuild_never_reparses_unchanged_files(self):
        db = self.repo / ".agent-cache/symbol-index.sqlite"
        _, first = symbol_index.sync_index(self.repo, db)
        self.assertEqual(first["updated"], 5)
        with mock.patch.object(symbol_index, "parse_file", side_effect=AssertionError("must not reparse")) as mocked:
            conn, second = symbol_index.sync_index(self.repo, db)
            conn.close()
        self.assertEqual(mocked.call_count, 0)
        self.assertEqual(second["updated"], 0)
        self.assertEqual(second["cached"], 5)

    def test_dirty_tracked_file_auto_updates_on_find_and_respects_mtime_cache(self):
        res = self.run_cli("build", "--repo", str(self.repo))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.write("app.py", (
            "import os\n"
            "MAX_ITEMS = 10\n"
            "class Engine:\n"
            "    def step(self, dt):\n"
            "        return os.getenv('APP_MODE', 'fast')\n"
            "def run_main():\n"
            "    return os.environ['APP_PORT']\n"
            "def dirty_helper():\n"
            "    return 42\n"
        ))
        # Ensure mtime/size changes even on fast filesystems.
        p = self.repo / "app.py"
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

        found = self.run_cli("find", "--repo", str(self.repo), "dirty_helper", "--kind", "func")
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn("app.py:8\tfunc\tdirty_helper\t", found.stdout)

        second = self.run_cli("build", "--repo", str(self.repo))
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("updated=0 cached=5", second.stdout)

    def test_find_filters_by_kind_and_truncates_with_footer(self):
        for i in range(10):
            self.write(f"extra_{i}.py", f"def probe_{i}():\n    return {i}\n")
        self.git("add", ".")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "more")
        res = self.run_cli("find", "--repo", str(self.repo), "probe_", "--kind", "func", "--limit", "4")
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = res.stdout.strip().splitlines()
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[-1], "+6 more")
        sigs = self.run_cli("find", "--repo", str(self.repo), "damaged", "--kind", "signal")
        self.assertIn("actor.gd:2\tsignal\tdamaged\t", sigs.stdout)
        methods = self.run_cli("find", "--repo", str(self.repo), "execute", "--kind", "func")
        self.assertIn("worker.mjs:3\tmethod\tJobRunner.execute\t", methods.stdout)

    def test_outline_env_and_targets_tables(self):
        outline = self.run_cli("outline", "--repo", str(self.repo), "actor.gd")
        self.assertEqual(outline.returncode, 0, outline.stderr)
        self.assertIn("actor.gd:1\tclass\tUnitActor\t", outline.stdout)
        self.assertIn("actor.gd:2\tsignal\tdamaged\t", outline.stdout)
        self.assertIn("actor.gd:3\tconst\tDEFAULT_SPEED\t", outline.stdout)
        self.assertIn("actor.gd:4\texport\tmax_health\t", outline.stdout)
        self.assertIn("actor.gd:5\tfunc\tmove_step\t", outline.stdout)
        self.assertIn("actor.gd:6\tenv\tACTOR_PROFILE\t", outline.stdout)

        env_res = self.run_cli("env", "--repo", str(self.repo))
        self.assertEqual(env_res.returncode, 0, env_res.stderr)
        for expected in (
            "ACTOR_PROFILE\tactor.gd:6",
            "APP_MODE\tapp.py:5",
            "APP_OUT_DIR\trun.sh:2",
            "APP_PORT\tapp.py:7",
            "RUNNER_TOKEN\tworker.mjs:4",
            "WORKER_QUEUE\tworker.mjs:8",
        ):
            self.assertIn(expected, env_res.stdout)

        filtered_env = self.run_cli("env", "--repo", str(self.repo), "RUNNER")
        self.assertEqual(filtered_env.stdout.strip(), "RUNNER_TOKEN\tworker.mjs:4")

        tgts = self.run_cli("targets", "--repo", str(self.repo))
        self.assertEqual(tgts.returncode, 0, tgts.stderr)
        self.assertIn("all\tMakefile:3", tgts.stdout)
        self.assertIn("check\tMakefile:4", tgts.stdout)
        self.assertIn("clean\tMakefile:6", tgts.stdout)
        filtered_tgts = self.run_cli("targets", "--repo", str(self.repo), "chk_nope")
        self.assertEqual(filtered_tgts.stdout, "")

    def test_deleted_and_reverted_tracked_files_update_cleanly(self):
        self.assertEqual(self.run_cli("build", "--repo", str(self.repo)).returncode, 0)
        self.write("app.py", "def temp_only():\n    return 1\n")
        p = self.repo / "app.py"
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        self.assertIn("temp_only", self.run_cli("find", "--repo", str(self.repo), "temp_only").stdout)
        self.git("checkout", "--", "app.py")
        self.assertEqual(self.run_cli("find", "--repo", str(self.repo), "temp_only").stdout, "")
        self.assertIn("Engine", self.run_cli("find", "--repo", str(self.repo), "Engine").stdout)
        self.git("rm", "-q", "run.sh")
        self.assertEqual(self.run_cli("env", "--repo", str(self.repo), "APP_OUT_DIR").stdout, "")

    def test_typescript_exports_and_python_from_os_imports(self):
        self.write("types.ts", (
            "export interface MetricSpec { name: string; }\n"
            "export enum PhaseKind { Cold, Warm }\n"
            "export const exportedHelper = (v: number) => v * 2;\n"
            "const fooValue = 1;\n"
            "export { fooValue };\n"
        ))
        self.write("cfg.py", (
            "from os import getenv, environ\n"
            "def read_cfg():\n"
            "    return getenv('CFG_HOST'), environ.get('CFG_USER'), 'CFG_FLAG' in environ\n"
        ))
        self.git("add", "types.ts", "cfg.py")
        custom_db = self.repo / "custom.sqlite"
        res = self.run_cli("build", "--repo", str(self.repo), "--db", str(custom_db))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(custom_db.is_file())
        out = self.run_cli("outline", "--repo", str(self.repo), "--db", str(custom_db), "types.ts").stdout
        self.assertIn("MetricSpec", out)
        self.assertIn("PhaseKind", out)
        self.assertIn("exportedHelper", out)
        self.assertIn("fooValue", out)
        envs = self.run_cli("env", "--repo", str(self.repo), "--db", str(custom_db)).stdout
        self.assertIn("CFG_HOST\tcfg.py:3", envs)
        self.assertIn("CFG_USER\tcfg.py:3", envs)
        self.assertIn("CFG_FLAG\tcfg.py:3", envs)

    def test_missing_outline_file_exits_nonzero_and_nongit_fallback_works(self):
        missing = self.run_cli("outline", "--repo", str(self.repo), "nope.py")
        self.assertNotEqual(missing.returncode, 0)
        with tempfile.TemporaryDirectory() as plain_dir:
            (Path(plain_dir) / "mod.py").write_text("def plain_fn():\n    return 1\n", encoding="utf-8")
            res = self.run_cli("find", "--repo", plain_dir, "plain_fn")
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("mod.py:1\tfunc\tplain_fn\t", res.stdout)

    def test_sql_ddl_extraction_and_kind_filters(self):
        self.write("schema.sql", (
            "CREATE TYPE mood_kind AS ENUM ('calm', 'alert');\n"
            "CREATE TABLE IF NOT EXISTS public.candles (\n"
            "    id BIGINT PRIMARY KEY,\n"
            "    symbol TEXT NOT NULL\n"
            ");\n"
            "CREATE OR REPLACE VIEW latest_candles AS\n"
            "    SELECT id, symbol FROM public.candles;\n"
            "CREATE INDEX idx_candles_symbol ON public.candles (symbol);\n"
            "CREATE FUNCTION compute_vwap(sym TEXT) RETURNS NUMERIC AS $$\n"
            "    SELECT 1.0;\n"
            "$$ LANGUAGE sql;\n"
        ))
        self.git("add", "schema.sql")
        out = self.run_cli("outline", "--repo", str(self.repo), "schema.sql")
        self.assertEqual(out.returncode, 0, out.stderr)
        for name in ("mood_kind", "public.candles", "latest_candles", "idx_candles_symbol", "compute_vwap"):
            self.assertIn(name, out.stdout)
        tables = self.run_cli("find", "--repo", str(self.repo), "candles", "--kind", "table")
        self.assertEqual(tables.returncode, 0, tables.stderr)
        self.assertIn("\ttable\t", tables.stdout)
        self.assertIn("candles", tables.stdout)
        self.assertNotIn("\tview\t", tables.stdout)

    def test_p1_untracked_content_hash_sparse_cs_and_syntax_salvage(self):
        # C3: untracked file discovered immediately.
        self.write("untracked_mod.py", "def brand_new_sym():\n    return 7\n")
        self.assertIn("untracked_mod.py:1", self.run_cli("find", "--repo", str(self.repo), "brand_new_sym").stdout)

        # C4: same-size, same-mtime dirty edit detected via content hash.
        app_p = self.repo / "app.py"
        st = app_p.stat()
        orig = app_p.read_text(encoding="utf-8")
        swapped = orig.replace("run_main", "run_next")
        self.assertEqual(len(orig), len(swapped))
        app_p.write_text(swapped, encoding="utf-8")
        os.utime(app_p, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertIn("run_next", self.run_cli("find", "--repo", str(self.repo), "run_next").stdout)
        self.assertNotIn("run_main", self.run_cli("find", "--repo", str(self.repo), "run_main").stdout)

        # C5: sparse-checkout unmaterialized tracked file indexed via git cat-file --batch.
        self.write("sparse_sym.py", "class SparseIndexOnly:\n    pass\n")
        self.git("add", "sparse_sym.py")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "sparse")
        self.git("update-index", "--skip-worktree", "sparse_sym.py")
        (self.repo / "sparse_sym.py").unlink()
        self.assertIn("sparse_sym.py:1", self.run_cli("find", "--repo", str(self.repo), "SparseIndexOnly").stdout)

        # C8: .cjs and .cs indexed cleanly without ABI crash or silent skip.
        self.write("extra.cjs", "function cjsSym() { return 1; }\n")
        self.write("Extra.cs", "public class CsWidget {\n    public void RunWidget() {}\n}\n")
        self.assertIn("extra.cjs", self.run_cli("find", "--repo", str(self.repo), "cjsSym").stdout)
        self.assertIn("Extra.cs", self.run_cli("find", "--repo", str(self.repo), "CsWidget").stdout)
        self.assertIn("Extra.cs", self.run_cli("find", "--repo", str(self.repo), "RunWidget").stdout)

        # C9: broken Python file salvages valid declarations.
        self.write("broken_py.py", "class SalvagedCls:\n    def ok(self):\n        return (\n")
        self.assertIn("SalvagedCls", self.run_cli("find", "--repo", str(self.repo), "SalvagedCls").stdout)

    def test_tracked_git_symlink_skipped(self):
        self.write("real_sym.py", "def real_target():\n    return 1\n")
        os.symlink("real_sym.py", self.repo / "alias_sym.py")
        self.git("add", "real_sym.py", "alias_sym.py")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "symlink")
        out = self.run_cli("find", "--repo", str(self.repo), "real_target").stdout
        self.assertIn("real_sym.py", out)
        self.assertNotIn("alias_sym.py", out)


if __name__ == "__main__":
    unittest.main()
