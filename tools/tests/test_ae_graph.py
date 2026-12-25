"""Comprehensive P1/P2/P3 tests for the pluggable ae-graph package and CLI."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from ae_graph import git_state, queries, schema, store

AE_GRAPH_SH = TOOLS / "ae-graph"
AE_GRAPH_PY = TOOLS / "ae_graph.py"


class AeGraphTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        self.write("core.py", (
            "class OpeningArtManifest:\n"
            "    def load_items(self):\n"
            "        return 1\n\n"
            "def compute_total(val):\n"
            "    return val + 1\n"
        ))
        self.write("app.py", (
            "import os\n"
            "from core import OpeningArtManifest, compute_total\n\n"
            "def start_app():\n"
            "    m = OpeningArtManifest()\n"
            "    env = os.getenv('APP_MODE', 'dev')\n"
            "    return compute_total(m.load_items()), env\n"
        ))
        self.write("test_core.py", (
            "import core\n\n"
            "def test_manifest():\n"
            "    assert core.compute_total(1) == 2\n"
        ))
        self.git("init", "-q", "-b", "main")
        self.git("add", ".")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "init")

    def write(self, rel: str, text: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def git(self, *args: str, cwd: Path | None = None) -> str:
        proc = subprocess.run(
            ["git", "-C", str(cwd or self.root), *args],
            capture_output=True, text=True, check=True,
        )
        return proc.stdout

    def run_cli(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(AE_GRAPH_PY), *args],
            cwd=str(cwd or self.root), capture_output=True, text=True, check=False,
        )

    def test_untracked_file_immediately_indexed_and_git_exclude_honored(self):
        self.write("brand_new_helper.py", "def freshly_written_fn():\n    return 99\n")
        self.write("excluded_dir/secret.py", "def never_index_me():\n    return 0\n")
        excl = self.root / ".git" / "info" / "exclude"
        excl.parent.mkdir(parents=True, exist_ok=True)
        excl.write_text("excluded_dir/\n", encoding="utf-8")

        res = self.run_cli("find", "--repo", str(self.root), "freshly_written_fn")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.startswith("SCOPE "), res.stdout)
        self.assertIn("untracked=1", res.stdout.splitlines()[0])
        self.assertIn("brand_new_helper.py:1", res.stdout)

        miss = self.run_cli("find", "--repo", str(self.root), "never_index_me")
        self.assertNotIn("excluded_dir", miss.stdout)

    def test_same_size_same_mtime_dirty_edit_detected_by_blake2b(self):
        first = self.run_cli("find", "--repo", str(self.root), "compute_total")
        self.assertIn("compute_total", first.stdout)

        target = self.root / "core.py"
        st = target.stat()
        orig = target.read_text(encoding="utf-8")
        # Exact same byte length replacement.
        updated = orig.replace("compute_total", "compute_value")
        self.assertEqual(len(orig), len(updated))
        target.write_text(updated, encoding="utf-8")
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))

        second = self.run_cli("find", "--repo", str(self.root), "compute_value")
        self.assertIn("compute_value", second.stdout)
        stale = self.run_cli("find", "--repo", str(self.root), "compute_total")
        self.assertNotIn("core.py:5\tfunc\tcompute_total", stale.stdout)

    def test_branch_switch_and_linked_worktree_isolation(self):
        self.run_cli("map", "--repo", str(self.root))
        wt = Path(self.tmp.name) / "wt-feat"
        self.git("worktree", "add", "-q", "-b", "feat/branch-b", str(wt))
        (wt / "feat_only.py").write_text("class BranchBClass:\n    pass\n", encoding="utf-8")
        self.git("add", "feat_only.py", cwd=wt)
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "feat", cwd=wt)

        main_res = self.run_cli("find", "--repo", str(self.root), "BranchBClass")
        self.assertIn("branch=main", main_res.stdout.splitlines()[0])
        self.assertNotIn("feat_only.py", main_res.stdout)

        wt_res = self.run_cli("find", "--repo", str(wt), "BranchBClass")
        self.assertIn("branch=feat/branch-b", wt_res.stdout.splitlines()[0])
        self.assertIn("feat_only.py:1", wt_res.stdout)

        # Separate resolved DBs, shared blob cache under primary .agent-cache.
        self.assertTrue((self.root / ".agent-cache" / "code-graph.sqlite").is_file())
        self.assertTrue((wt / ".agent-cache" / "code-graph.sqlite").is_file())
        self.assertTrue((self.root / ".agent-cache" / "code-graph" / "blobs-v2.sqlite").is_file())

    def test_turn0_repo_map_refreshes_on_head_drift_and_never_serves_stale_branch(self):
        self.run_cli("map", "--repo", str(self.root))
        before = "\n".join(queries.read_turn0_repo_map(self.root, TOOLS))
        self.assertIn("REPO_MAP:", before)

        self.git("switch", "-q", "-c", "feat/new-hub")
        self.write("new_hub.py", "class FreshBranchHub:\n    def run(self):\n        return 7\n")
        self.git("add", "new_hub.py")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "hub")

        after = "\n".join(queries.read_turn0_repo_map(self.root, TOOLS))
        self.assertIn("new_hub.py", after)

    def test_turn0_repo_map_large_repo_reports_stale_instead_of_old_branch(self):
        conn, _, _ = store.sync_graph(self.root)
        with conn:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('tracked_total', '5000')")
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('head_sha', '0000000000000000000000000000000000000000')")
        conn.close()
        lines = queries.read_turn0_repo_map(self.root, TOOLS)
        self.assertTrue(lines[0].startswith("REPO_MAP: stale (HEAD 0000000 ->"), lines)

    def test_turn0_repo_map_shows_active_edits_for_untracked_code(self):
        self.run_cli("map", "--repo", str(self.root))
        self.write("wip_service.py", "class WipService:\n    pass\n")
        lines = queries.read_turn0_repo_map(self.root, TOOLS)
        joined = "\n".join(lines)
        self.assertIn("ACTIVE_EDITS:", joined)
        self.assertIn("wip_service.py", joined)

    def test_sparse_worktree_unmaterialized_tracked_file_read_via_cat_file_batch(self):
        # Remove clean tracked file from disk without marking it dirty in git index.
        self.write("sparse_mod.py", "class SparsePreserved:\n    def ok(self):\n        return True\n")
        self.git("add", "sparse_mod.py")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "sparse")
        self.git("update-index", "--skip-worktree", "sparse_mod.py")
        (self.root / "sparse_mod.py").unlink()

        res = self.run_cli("find", "--repo", str(self.root), "SparsePreserved")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("sparse_mod.py:1", res.stdout)
        self.assertIn("virtual_blobs=1", res.stdout)

    def test_python_syntax_error_salvages_declarations_and_warns_loudly(self):
        self.write("broken.py", "class HalfWritten:\n    def ok_method(self):\n        return (\n")
        res = self.run_cli("find", "--repo", str(self.root), "HalfWritten")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("parse_errors=1", res.stdout.splitlines()[0])
        self.assertIn("broken.py:1", res.stdout)
        self.assertIn("WARN: parse_errors=1", res.stdout)

    def test_cjs_cs_tsx_and_sql_blind_spots_fixed(self):
        self.write("legacy.cjs", "module.exports = function legacyRunner() { return process.env.CJS_FLAG; };\nfunction cjsHelper() {}\n")
        self.write("Widget.tsx", "export function WidgetCard() { return <div>ok</div>; }\n")
        self.write("GameNode.cs", "public class PlayerNode { public void TickNode() {} }\n")
        self.write("schema.sql", "CREATE TABLE trade_events (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id));\n")

        self.assertIn("legacy.cjs", self.run_cli("find", "--repo", str(self.root), "cjsHelper").stdout)
        self.assertIn("Widget.tsx", self.run_cli("find", "--repo", str(self.root), "WidgetCard").stdout)
        self.assertIn("schema.sql", self.run_cli("schema", "--repo", str(self.root), "trade_events").stdout)
        # C# must index via tree-sitter when ABI-compatible or deterministic stdlib fallback.
        cs_cls = self.run_cli("find", "--repo", str(self.root), "PlayerNode").stdout
        cs_fn = self.run_cli("find", "--repo", str(self.root), "TickNode").stdout
        self.assertIn("GameNode.cs", cs_cls)
        self.assertIn("GameNode.cs", cs_fn)

    def test_token_normalized_find_prevents_duplicates_across_naming_styles(self):
        for query in ("opening_art", "OpeningArt", "art manifest", "openingartmanifest"):
            res = self.run_cli("find", "--repo", str(self.root), query)
            self.assertIn("OpeningArtManifest", res.stdout, f"missed for query={query!r}")

    def test_synced_files_tagged_with_upstream_source(self):
        self.write("addons/pack_a/helper.gd", "class_name SyncedHelper\nfunc ping():\n    pass\n")
        self.write("axioms-packs.lock.json", json.dumps({
            "source_repo": "UpstreamLib",
            "packs": {"pack_a": {"dest": "addons/pack_a"}},
        }))
        res = self.run_cli("find", "--repo", str(self.root), "SyncedHelper")
        self.assertIn("[SYNCED_FROM UpstreamLib:pack_a]", res.stdout)

    def test_nested_godot_roots_scope_res_uris_and_tscn_wiring(self):
        self.write("sub_a/project.godot", '[application]\nrun/main_scene="res://main.tscn"\n[autoload]\nHud="*res://hud.gd"\n')
        self.write("sub_a/hud.gd", "extends Node\nfunc show_hud():\n    pass\n")
        self.write("sub_a/main.gd", "extends Node\nconst H = preload(\"res://hud.gd\")\nfunc on_go():\n    pass\n")
        self.write("sub_a/main.tscn", '[ext_resource type="Script" path="res://main.gd" id="1"]\n[connection signal="pressed" from="Btn" to="." method="on_go"]\n')

        self.write("sub_b/project.godot", '[application]\nrun/main_scene="res://main.tscn"\n')
        self.write("sub_b/main.gd", "extends Node\nfunc b_only():\n    pass\n")
        self.write("sub_b/main.tscn", '[ext_resource type="Script" path="res://main.gd" id="1"]\n')

        routes = self.run_cli("routes", "--repo", str(self.root)).stdout
        self.assertIn("DECLARES_ENTRY", routes)
        self.assertIn("file:sub_a/main.tscn", routes)
        self.assertIn("file:sub_b/main.tscn", routes)
        self.assertIn("ATTACHES_SCRIPT", routes)
        self.assertIn("file:sub_a/main.gd", routes)
        self.assertIn("REGISTERS_AUTOLOAD", routes)
        self.assertIn("CONNECTS_SIGNAL", routes)

    def test_overlay_spi_promotes_edge_tier_without_duplicates(self):
        class FakeExactOverlay:
            provider_id = "fake-scip"
            version = "1.0"

            def apply_overlay(self, conn, scope):
                row = conn.execute(
                    "SELECT src_id, dst_id, callsite_line FROM edges WHERE kind = 'CALLS' LIMIT 1"
                ).fetchone()
                self.assert_pair = row
                conn.execute(
                    "INSERT INTO edges(src_id, dst_id, kind, tier, confidence, provider, callsite_line, detail) "
                    "VALUES (?, ?, 'CALLS', ?, 1.0, 'fake-scip', ?, 'exact') "
                    "ON CONFLICT(src_id, dst_id, kind, callsite_line) DO UPDATE SET "
                    "tier = excluded.tier, confidence = excluded.confidence, provider = excluded.provider",
                    (row[0], row[1], int(schema.EdgeTier.EXACT_COMPILER), row[2]),
                )
                return 0

        ov = FakeExactOverlay()
        conn, _, _ = store.sync_graph(self.root, overlays=[ov])
        promoted = conn.execute(
            "SELECT tier, provider, COUNT(*) FROM edges WHERE src_id = ? AND dst_id = ? AND kind = 'CALLS' AND callsite_line = ?",
            (ov.assert_pair[0], ov.assert_pair[1], ov.assert_pair[2]),
        ).fetchone()
        conn.close()
        self.assertEqual(promoted, (int(schema.EdgeTier.EXACT_COMPILER), "fake-scip", 1))

    def test_impact_excludes_heuristic_by_default_and_surfaces_tests(self):
        # core.py is imported by app.py (STATIC_AST) and test_core.py (TESTS glue).
        default_imp = self.run_cli("impact", "--repo", str(self.root), "core.py")
        self.assertIn("TESTS: test_core.py", default_imp.stdout)
        self.assertNotIn("\theuristic\t", default_imp.stdout)

        with_heur = self.run_cli("impact", "--repo", str(self.root), "--include-heuristic", "compute_total")
        self.assertIn("heuristic", with_heur.stdout)

    def test_outline_reports_line_spans_and_degrees(self):
        res = self.run_cli("outline", "--repo", str(self.root), "core.py")
        self.assertIn("core.py:1-3\tclass\tOpeningArtManifest", res.stdout)
        self.assertIn("in=", res.stdout)
        self.assertIn("out=", res.stdout)

    def test_routes_detects_python_http_decorator(self):
        self.write("api.py", "class App:\n    def get(self, p): return lambda f: f\napp = App()\n@app.get('/api/v1/health')\ndef health():\n    return {'ok': True}\n")
        res = self.run_cli("routes", "--repo", str(self.root), "health")
        self.assertIn("EXPOSES_ROUTE", res.stdout)
        self.assertIn("route:GET:/api/v1/health", res.stdout)

    def test_multi_repo_parent_emits_explicit_guidance_and_skips_child_repos(self):
        parent = Path(self.tmp.name) / "ws"
        parent.mkdir()
        sub = parent / "child_repo"
        sub.mkdir()
        self.git("init", "-q", cwd=sub)
        lines = queries.read_turn0_repo_map(parent, TOOLS)
        self.assertEqual(lines, ["REPO_MAP: multi-repo workspace -> pass --repo <repo>"])
        scope = git_state.resolve_scope(parent)
        self.assertTrue(scope.is_multi_repo_parent)
        entries, _, _ = git_state.enumerate_files(scope)
        self.assertEqual(entries, {})

    def test_pagerank_map_focus_and_shell_wrapper(self):
        res = subprocess.run(
            [str(AE_GRAPH_SH), "map", "--repo", str(self.root), "--focus", "core.py", "--budget", "120"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.startswith("SCOPE "))
        self.assertIn("core.py", res.stdout)

    def test_env_targets_callers_callees_neighbors_and_doctor(self):
        self.write("Makefile", "export APP_MODE=prod\ncheck:\n\tpytest\n")
        self.assertIn("APP_MODE", self.run_cli("env", "--repo", str(self.root)).stdout)
        self.assertIn("check", self.run_cli("targets", "--repo", str(self.root)).stdout)
        self.assertIn("compute_total", self.run_cli("callees", "--repo", str(self.root), "start_app").stdout)
        self.assertIn("start_app", self.run_cli("callers", "--repo", str(self.root), "compute_total").stdout)
        self.assertIn("h1", self.run_cli("neighbors", "--repo", str(self.root), "core.py").stdout)
        doc = self.run_cli("doctor", "--repo", str(self.root), "--gc")
        self.assertIn("PROVIDER builtin-core=2.5", doc.stdout)
        self.assertIn("GC_VACUUMED: 1", doc.stdout)

    def test_gdscript_extends_plus_broken_syntax_still_reports_parse_error(self):
        self.write("broken.gd", "extends Node\nfunc ((( broken !!!\n    return ???\n")
        res = self.run_cli("doctor", "--repo", str(self.root))
        self.assertEqual(res.returncode, 0, res.stderr)
        doc = json.loads(self.run_cli("doctor", "--repo", str(self.root), "--json").stdout)
        if doc["parsers"].get("gdscript") == "tree-sitter":
            self.assertIn("parse_errors=1", res.stdout.splitlines()[0])

    def test_turn0_repo_map_excludes_vendor_minified_and_ranks_classes_first(self):
        self.write("vendor/three.min.js", "function minFn() { return 1; }\n")
        self.write("svc.py", "def _helper():\n    pass\nclass PrimaryService:\n    pass\n")
        lines = queries.read_turn0_repo_map(self.root, TOOLS)
        if lines[0].startswith("REPO_MAP: cold"):
            self.run_cli("map", "--repo", str(self.root))
            lines = queries.read_turn0_repo_map(self.root, TOOLS)
        self.assertNotIn("three.min.js", lines[0])
        self.assertIn("svc.py(PrimaryService", lines[0])
        self.assertIn("three.min.js", self.run_cli("find", "--repo", str(self.root), "minFn").stdout)

    def test_turn0_read_only_fast_path_skips_sync_when_clean_and_matching_head(self):
        self.run_cli("map", "--repo", str(self.root))
        with mock.patch.object(queries, "sync_graph", side_effect=AssertionError("should stay read-only")):
            lines = queries.read_turn0_repo_map(self.root, TOOLS)
        self.assertTrue(lines[0].startswith("REPO_MAP:"))

    def test_tracked_git_symlink_skipped_not_parsed_as_virtual_blob(self):
        real = self.write("real.gd", "extends Node\nfunc real_sym():\n    pass\n")
        link = self.root / "link.gd"
        os.symlink(real.name, link)
        self.git("add", "real.gd", "link.gd")
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "symlink")
        doc = json.loads(self.run_cli("doctor", "--repo", str(self.root), "--json").stdout)
        self.assertEqual(doc["scope"]["parse_errors"], 0)
        self.assertEqual(doc["scope"]["virtual_blobs"], 0)
        found = self.run_cli("find", "--repo", str(self.root), "real_sym").stdout
        self.assertIn("real.gd", found)
        self.assertNotIn("link.gd", found)

    def test_c_function_and_typedef_declarations_extracted_without_parse_error(self):
        self.write(
            "trace.c",
            "#ifdef FOO\n__attribute__((destructor)) static void trace_summary(void) {}\n#endif\ntypedef void (*cb_fn)(int);\n",
        )
        doc = json.loads(self.run_cli("doctor", "--repo", str(self.root), "--json").stdout)
        self.assertEqual(doc["scope"]["parse_errors"], 0)
        self.assertIn("trace_summary", self.run_cli("find", "--repo", str(self.root), "trace_summary").stdout)
        self.assertIn("cb_fn", self.run_cli("find", "--repo", str(self.root), "cb_fn").stdout)

    def test_map_excludes_vendor_minified_and_demotes_heuristic_test_hubs(self):
        self.write("vendor/three.min.js", "function minFn() { return 1; }\n")
        self.write("tests/test_noise.py", "def task():\n    return 1\n")
        for idx in range(5):
            self.write(f"caller_{idx}.py", "def run():\n    return task()\n")
        mp = self.run_cli("map", "--repo", str(self.root)).stdout
        self.assertNotIn("three.min.js", mp)
        lines = [ln.split("\t", 1)[0] for ln in mp.splitlines()[1:] if "\t" in ln]
        self.assertLess(lines.index("core.py"), lines.index("tests/test_noise.py"))

    def test_callers_deduplicates_repeated_callsites_and_impact_surfaces_all_tests(self):
        self.write("app.py", (
            "from core import compute_total\n\n"
            "def start_app():\n"
            "    a = compute_total(1)\n"
            "    b = compute_total(2)\n"
            "    c = compute_total(3)\n"
            "    d = compute_total(4)\n"
            "    return a + b + c + d\n"
        ))
        callers = self.run_cli("callers", "--repo", str(self.root), "compute_total").stdout
        start_lines = [ln for ln in callers.splitlines() if "\tstart_app\t" in ln]
        self.assertEqual(len(start_lines), 1, callers)
        self.assertIn("x4@", start_lines[0])
        for idx in range(35):
            self.write(f"mod_{idx}.py", "import core\n")
        self.write("tests/test_extra.py", "import core\n")
        imp = self.run_cli("impact", "--repo", str(self.root), "core.py").stdout
        self.assertIn("TESTS:", imp)
        self.assertIn("tests/test_extra.py", imp)

    def test_gdscript_class_name_references_and_calls_visible_to_callers_and_impact(self):
        self.write("state.gd", (
            "class_name EncounterState\n"
            "extends RefCounted\n"
            "static func build_world():\n"
            "    return null\n"
        ))
        self.write("runner.gd", (
            "extends Node\n"
            "func _ready():\n"
            "    var s: EncounterState = EncounterState.new()\n"
            "    EncounterState.build_world()\n"
            "    return s\n"
        ))
        callers = self.run_cli("callers", "--repo", str(self.root), "EncounterState").stdout
        self.assertIn("runner.gd", callers)
        imp = self.run_cli("impact", "--repo", str(self.root), "EncounterState").stdout
        self.assertIn("runner.gd", imp)

    def test_find_zero_hits_with_matching_parse_error_file_warns_and_logs_tool_defect(self):
        self.write("broken_target.gd", "extends Node\nfunc ((( !!!\n")
        res = self.run_cli("find", "--repo", str(self.root), "broken_target")
        doc = json.loads(self.run_cli("doctor", "--repo", str(self.root), "--json").stdout)
        if doc["parsers"].get("gdscript") == "tree-sitter":
            self.assertIn("WARN:", res.stdout)
            incidents = self.root / ".agent-cache" / "hook-incidents.jsonl"
            self.assertTrue(incidents.is_file())
            row = json.loads(incidents.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual(row["kind"], "tool_defect")
            self.assertEqual(row["tool"], "ae-graph")
            self.assertEqual(row["symptom"], "missing-symbol")
        else:
            self.assertIn("WARN:", res.stdout)

    def test_outline_warns_when_nonempty_file_has_zero_declarations(self):
        central_path = TOOLS.parent / ".agent-cache" / "cross-repo-defects.jsonl"
        prior = central_path.read_bytes() if central_path.is_file() else None
        def _restore():
            if prior is None:
                central_path.unlink(missing_ok=True)
            else:
                central_path.write_bytes(prior)
        self.addCleanup(_restore)

        self.write("constants_only.txt", "plain non-empty text\n")
        res = self.run_cli("outline", "--repo", str(self.root), "constants_only.txt")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("WARN: no declarations indexed for constants_only.txt", res.stdout)
        self.assertIn("tool_feedback.py", res.stdout)
        self.assertFalse((self.root / ".agent-cache" / "hook-incidents.jsonl").exists())

        self.write("no_defs.py", "x = 1\ny = 2\n")
        res_py = self.run_cli("outline", "--repo", str(self.root), "no_defs.py")
        self.assertIn("WARN: no declarations indexed for no_defs.py", res_py.stdout)
        inc_rows = [json.loads(ln) for ln in (self.root / ".agent-cache" / "hook-incidents.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(r.get("kind") == "tool_defect" and r.get("tool") == "ae-graph" for r in inc_rows))

    def test_sync_graph_readonly_fallback_existing_and_tempdir(self):
        import errno
        from unittest import mock

        from ae_graph import store

        self.write("sample.py", "def alpha():\n    return 1\n")
        conn0, _, counts0 = store.sync_graph(self.root)
        conn0.close()
        self.assertGreaterEqual(counts0["indexed_files"], 1)

        existing_db = self.root / store.DEFAULT_DB_REL
        self.assertTrue(existing_db.is_file())
        with mock.patch.object(store, "_open_writable_checkout_db", side_effect=OSError(errno.EROFS, "Read-only")):
            conn_ro, _, counts_ro = store.sync_graph(self.root, db_path=existing_db)
            try:
                self.assertEqual(counts_ro.get("readonly"), 1)
                self.assertEqual(counts_ro["indexed_files"], counts0["indexed_files"])
            finally:
                conn_ro.close()

        missing_ro = self.root / "ro_sub" / "missing.sqlite"
        orig_open = store._open_writable_checkout_db
        def fail_primary(path):
            if path == missing_ro.resolve():
                raise OSError(errno.EROFS, "Read-only")
            return orig_open(path)
        with mock.patch.object(store, "_open_writable_checkout_db", side_effect=fail_primary):
            conn_fb, _, counts_fb = store.sync_graph(self.root, db_path=missing_ro)
            try:
                self.assertGreaterEqual(counts_fb["indexed_files"], 1)
            finally:
                conn_fb.close()

    def test_outline_and_walk_normalize_absolute_subdir_and_multirepo_paths(self):
        ws = Path(self.tmp.name) / "multi_ws"
        sub = ws / "alpha_repo"
        sub.mkdir(parents=True)
        (ws / ".git").mkdir()  # Non-repo empty .git dir at workspace parent must still be treated as nogit.
        (sub / "pkg").mkdir()
        (sub / "pkg" / "view.gd").write_text(
            "extends Control\nfunc render_box() -> void:\n\tpass\n",
            encoding="utf-8",
        )
        helper_gd = sub / "pkg" / "helper.gd"
        helper_gd.write_text(
            'extends Control\n'
            'const RouteView = preload("view.gd")\n'
            'const PanelTheme = preload("view.gd")\n'
            'static func format_altitude(v: float) -> String:\n'
            '\treturn str(v)\n',
            encoding="utf-8",
        )
        (sub / "Makefile").write_text("verify:\n\t@echo ok\n", encoding="utf-8")
        (sub / "ignored_dir").mkdir()
        (sub / "ignored_dir" / "skip_me.py").write_text("def skip_fn():\n    return 0\n", encoding="utf-8")
        self.git("init", "-q", "-b", "main", cwd=sub)
        excl = sub / ".git" / "info" / "exclude"
        excl.parent.mkdir(parents=True, exist_ok=True)
        excl.write_text("ignored_dir/\n.agent-cache/\n", encoding="utf-8")
        self.git("add", "pkg/view.gd", "pkg/helper.gd", "Makefile", cwd=sub)
        self.git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "init", cwd=sub)

        # 1. Absolute path with explicit --repo extracts full PascalCase const names without collision.
        out_abs = self.run_cli("outline", "--repo", str(sub), str(helper_gd))
        self.assertEqual(out_abs.returncode, 0, out_abs.stderr)
        self.assertIn("\tconst\tRouteView\t", out_abs.stdout)
        self.assertIn("\tconst\tPanelTheme\t", out_abs.stdout)
        self.assertIn("\tfunc\tformat_altitude\t", out_abs.stdout)

        # 2. Multi-repo workspace parent (--repo ws) auto-resolves child repo for abs and relative paths.
        out_ws_abs = self.run_cli("outline", "--repo", str(ws), str(helper_gd), cwd=ws)
        self.assertIn("\tfunc\tformat_altitude\t", out_ws_abs.stdout)
        out_ws_rel = self.run_cli("outline", "--repo", ".", "alpha_repo/pkg/helper.gd", cwd=ws)
        self.assertIn("\tfunc\tformat_altitude\t", out_ws_rel.stdout)

        # 3. Subdirectory CWD with --repo . and local filename resolves relative to repo root.
        out_sub = self.run_cli("outline", "--repo", ".", "helper.gd", cwd=sub / "pkg")
        self.assertIn("pkg/helper.gd:", out_sub.stdout)
        self.assertIn("\tfunc\tformat_altitude\t", out_sub.stdout)

        # 4. Relative GDScript preload links IMPORTS edge and absolute path works in callees.
        callees = self.run_cli("callees", "--repo", str(ws), str(helper_gd), cwd=ws)
        self.assertIn("IMPORTS", callees.stdout)
        self.assertIn("pkg/view.gd", callees.stdout)

        # 5. Makefile outline lists targets instead of logging a false zero_declarations defect.
        out_mk = self.run_cli("outline", "--repo", str(sub), "Makefile")
        self.assertIn("Makefile:1-1\ttarget\tverify\t", out_mk.stdout)

        # 6. Outside-repo and git-excluded files never log false tool_defect incidents.
        outside = Path(self.tmp.name) / "outside_script.py"
        outside.write_text("def outside_fn():\n    return 1\n", encoding="utf-8")
        self.run_cli("outline", "--repo", str(sub), str(outside))
        self.run_cli("outline", "--repo", str(sub), "ignored_dir/skip_me.py")

        self.assertFalse((ws / ".agent-cache" / "hook-incidents.jsonl").exists())
        self.assertFalse((sub / ".agent-cache" / "hook-incidents.jsonl").exists())

    def test_gdscript_inner_classes_enums_top_vars_and_extends_aliases_index_cleanly(self):
        self.write("buffers.gd", (
            "extends RefCounted\n"
            "class Segment:\n"
            "\textends RefCounted\n"
            "\tvar flags: Dictionary[int, bool] = {}\n"
            "class SolverBuffer:\n"
            "\tvar items: Array[Segment] = []\n"
        ))
        self.write("state_holder.gd", (
            "extends Node\n"
            "enum Phase { IDLE, ACTIVE }\n"
            "@onready var indicator: Node = null\n"
            "var active_count := 0\n"
        ))
        self.write("alias_stub.gd", (
            '@tool\n'
            'extends "state_holder.gd"\n'
            '## Shared inheritance alias.\n'
        ))
        doc = json.loads(self.run_cli("doctor", "--repo", str(self.root), "--json").stdout)
        self.assertEqual(doc["scope"]["parse_errors"], 0)

        out_buf = self.run_cli("outline", "--repo", str(self.root), "buffers.gd")
        self.assertIn("\tclass\tSegment\t", out_buf.stdout)
        self.assertIn("\tclass\tSolverBuffer\t", out_buf.stdout)

        out_state = self.run_cli("outline", "--repo", str(self.root), "state_holder.gd")
        self.assertIn("\ttype\tPhase\t", out_state.stdout)
        self.assertIn("\tvar\tindicator\t", out_state.stdout)
        self.assertIn("\tvar\tactive_count\t", out_state.stdout)

        out_alias = self.run_cli("outline", "--repo", str(self.root), "alias_stub.gd")
        self.assertEqual(out_alias.returncode, 0)
        callees_alias = self.run_cli("callees", "--repo", str(self.root), "alias_stub.gd")
        self.assertIn("INHERITS", callees_alias.stdout)
        self.assertIn("state_holder.gd", callees_alias.stdout)
        self.assertFalse((self.root / ".agent-cache" / "hook-incidents.jsonl").exists())

    def test_outline_self_heals_prior_zero_declaration_defect_once_symbols_exist(self):
        self.write("draft.py", "x = 1\n")
        first = self.run_cli("outline", "--repo", str(self.root), "draft.py")
        self.assertIn("WARN: no declarations indexed for draft.py", first.stdout)
        inc_file = self.root / ".agent-cache" / "hook-incidents.jsonl"
        self.assertTrue(inc_file.is_file())

        self.write("draft.py", "def ready_fn():\n    return 1\n")
        second = self.run_cli("outline", "--repo", str(self.root), "draft.py")
        self.assertIn("\tfunc\tready_fn\t", second.stdout)
        remaining = [
            json.loads(ln)
            for ln in (inc_file.read_text(encoding="utf-8").splitlines() if inc_file.is_file() else [])
            if ln.strip()
        ]
        self.assertEqual([r for r in remaining if r.get("kind") == "tool_defect"], [])
        resolved_file = self.root / ".agent-cache" / "hook-incidents-resolved.jsonl"
        self.assertTrue(resolved_file.is_file())


if __name__ == "__main__":
    unittest.main()
