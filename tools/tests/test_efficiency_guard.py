"""Tests for tools/efficiency_guard.py bounded allowlist, prohibitions, and LOOP_STOP."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import efficiency_guard  # noqa: E402


class EfficiencyGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)

    def _eval(self, cmd: str, session: str = "s1") -> tuple[bool, str]:
        return efficiency_guard.evaluate(cmd, self.repo, session=session)

    def test_allows_bounded_efficiency_tools_terse_git_and_reduction_pipes(self):
        allowed_cmds = [
            "tools/quiet-run -- pytest -q",
            "QUIET_RUN_LOG_DIR=.verification/logs ../agentic-engineering/tools/quiet-run -- make check",
            "ast-grep run -p 'def $F' src/",
            "sg -p 'foo($X)' .",
            "python3 tools/symbol_index.py find --repo . Engine",
            "python3 tools/compact_probe.py dir src/ --max 20",
            "python3 tools/repo_card.py --root .",
            "python3 tools/toolchain.py doctor",
            "python3 tools/work_audit.py --root .",
            "../tools/make check-quiet REPO=SampleGame",
            "make resume",
            "make check-quiet",
            "git status -sb",
            "git diff --stat",
            "git log --oneline -n 10",
            "git add tools/a.py && git commit -m 'msg'",
            "ffprobe -v error -of json clip.mp4 | jq -r '.format.duration'",
            "ffprobe -v error -of json clip.mp4 | ae-jq '.format'",
            "ae-jq '.selected' audit.json",
            "jq -c '.selected' audit.json",
            "jq --raw-output0 '.name' audit.json",
            "cat metrics.csv | duckdb -c 'SELECT count(*) FROM read_csv_auto(\"/dev/stdin\")'",
            "rg -n 'FAIL' .agent-cache/logs/run1/full.log",
            "git commit -m 'fix while sleep issue'",
            "python3 -W ignore tools/symbol_index.py build --repo .",
            "rg -n 'FAIL' app.log",
            "rg -n 'FAIL' app.log | head -n 5",
        ]
        for cmd in allowed_cmds:
            with self.subTest(cmd=cmd):
                ok, reason = self._eval(cmd)
                self.assertTrue(ok, f"{cmd} rejected: {reason}")

    def test_rejects_bare_pretty_jq(self):
        for cmd in (
            "jq '.selected' audit.json",
            "jq --arg k -r '.' audit.json",
            "jq -n '$ARGS.positional' --args -r foo",
            "jq -n '$ARGS.json' --jsonargs -c 1",
            "jq -Lsrc '.' audit.json",
            "jq -fr audit.json",
            "ffprobe -v error -of json clip.mp4 | jq '.format'",
        ):
            with self.subTest(cmd=cmd):
                ok, reason = self._eval(cmd, session=f"jq-{hash(cmd)}")
                self.assertFalse(ok)
                self.assertIn("verbose_jq", reason)

    def test_rejects_unbounded_commands_with_quiet_run_instruction(self):
        unbounded = (
            "pytest -q",
            "python3 -m unittest",
            "make check",
            "ls -la src/",
            "git status",
            "git diff",
            "cat big.log",
            "pytest -q | ae-jq .",
            "true | pytest -q | head -n 5",
            "python3 /tmp/untrusted/symbol_index.py",
        )
        for cmd in unbounded:
            with self.subTest(cmd=cmd):
                ok, reason = self._eval(cmd, session=f"unb-{hash(cmd)}")
                self.assertFalse(ok)
                self.assertIn("quiet-run --", reason)

    def test_forbids_env_probing_code_grep_find_and_polling_even_inside_quiet_run(self):
        forbidden = [
            ("which python3", "env_probe"),
            ("command -v ruff", "env_probe"),
            ("env command -v python3", "env_probe"),
            ("env -S 'which python3'", "env_probe"),
            ("ls -la .venv/bin", "env_probe"),
            ("tools/quiet-run -- which pytest", "env_probe"),
            ("tools/quiet-run -- bash -c 'which python3'", "env_probe"),
            ("tools/quiet-run -- sh -c 'rg -n foo src/'", "code_grep"),
            ("tools/quiet-run -- bash -c 'find . -name *.py'", "code_grep"),
            ("tools/quiet-run -- bash -c 'sleep 10'", "polling"),
            ("tools/quiet-run -- env command -v python3", "env_probe"),
            ("tools/quiet-run -- bash <<EOF\nwhich python3\nEOF", "env_probe"),
            ("true | rg -n secret src/ | head -n 5", "code_grep"),
            ("echo src/ | xargs rg -n secret", "code_grep"),
            ("find src/ -name '*.py'", "code_grep"),
            ("rg -n 'def main' tools/", "code_grep"),
            ("rg --files", "code_grep"),
            ("tools/quiet-run -- rg 'CREATE TABLE' db/", "code_grep"),
            ("while true; do sleep 2; cat log; done", "polling"),
            ("tail -f server.log", "polling"),
        ]
        for idx, (cmd, expected_tag) in enumerate(forbidden):
            with self.subTest(cmd=cmd):
                ok, reason = self._eval(cmd, session=f"forb-{idx}")
                self.assertFalse(ok)
                self.assertIn(expected_tag, reason)

    def test_repeated_status_poll_triggers_polling_rejection(self):
        ok1, _ = self._eval("ls logs/", session="poll-sess")
        self.assertFalse(ok1)  # ls is unbounded
        # Two identical terse ls inside quiet-run? Check POLL_HEADS via pipeline or allowed bounded ls?
        # Use `git status` -> no, `ls` isn't in POLL_HEADS allowlist directly, check `cat` piped to `head`:
        ok_a, _ = self._eval("cat a.txt | head -n 5", session="poll-2")
        self.assertTrue(ok_a)
        ok_b, reason_b = self._eval("cat a.txt | head -n 5", session="poll-2")
        self.assertFalse(ok_b)
        self.assertIn("polling", reason_b)

    def test_loop_stop_circuit_breaker_on_3_consecutive_or_2_identical_blocks(self):
        ok1, r1 = self._eval("pytest -q", session="loop1")
        self.assertFalse(ok1)
        self.assertNotIn("LOOP_STOP", r1)
        ok2, r2 = self._eval("pytest -q", session="loop1")
        self.assertFalse(ok2)
        self.assertIn("LOOP_STOP", r2)

        # 3 different blocks in one session also trigger LOOP_STOP, and an allowed command resets
        self.assertFalse(self._eval("pytest -q", session="loop2")[0])
        self.assertFalse(self._eval("which python", session="loop2")[0])
        self.assertTrue(self._eval("git status -sb", session="loop2")[0])
        self.assertFalse(self._eval("make test", session="loop2")[0])
        ok_mid, r_mid = self._eval("rg foo tools/", session="loop2")
        self.assertFalse(ok_mid)
        self.assertNotIn("LOOP_STOP", r_mid)
        ok_3rd, r_3rd = self._eval("find . -name '*.py'", session="loop2")
        self.assertFalse(ok_3rd)
        self.assertIn("LOOP_STOP", r_3rd)

        incidents = (self.repo / ".agent-cache" / "hook-incidents.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(incidents), 2)
        self.assertEqual(json.loads(incidents[-1])["kind"], "loop_stop")

    def test_executable_drop_in_rewrites_and_python_c_evasion(self):
        import shlex
        import subprocess

        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text("def unique_needle_fn():\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "init", "-q", "-b", "main"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "add", "src/app.py"], check=True)
        subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "init"],
            check=True,
        )

        # rg -> executable ae-graph find rewrite
        ok_rg, msg_rg = self._eval("rg -n unique_needle_fn src/", session="rw-rg")
        self.assertFalse(ok_rg)
        self.assertIn("Try: ", msg_rg)
        rg_cmd = shlex.split(msg_rg.split("Try: ", 1)[1])
        run_rg = subprocess.run(rg_cmd, cwd=self.repo, capture_output=True, text=True, check=False)
        self.assertEqual(run_rg.returncode, 0, run_rg.stderr)
        self.assertIn("unique_needle_fn", run_rg.stdout)

        # find -> executable compact_probe.py dir rewrite
        ok_f, msg_f = self._eval("find src/ -name '*.py'", session="rw-find")
        self.assertFalse(ok_f)
        f_cmd = shlex.split(msg_f.split("Try: ", 1)[1])
        run_f = subprocess.run(f_cmd, cwd=self.repo, capture_output=True, text=True, check=False)
        self.assertEqual(run_f.returncode, 0, run_f.stderr)
        self.assertIn("app.py", run_f.stdout)

        # which, jq, and quoted unbounded pytest preserve exact rewrites
        ok_w, msg_w = self._eval("which ruff", session="rw-which")
        self.assertFalse(ok_w)
        self.assertIn("toolchain.py doctor", msg_w)

        ok_jq, msg_jq = self._eval("jq '.a' data.json", session="rw-jq")
        self.assertFalse(ok_jq)
        self.assertIn("Try: ", msg_jq)
        self.assertIn("ae-jq", msg_jq)

        ok_q, msg_q = self._eval("pytest -k 'my test'", session="rw-quoted")
        self.assertFalse(ok_q)
        self.assertIn("'my test'", msg_q)

        # python -c repo-walking evasion blocked, legitimate probe allowed
        ok_ev, msg_ev = self._eval('tools/quiet-run -- python3 -c "import os; print(list(os.walk(\'.\')))"', session="rw-ev")
        self.assertFalse(ok_ev)
        self.assertIn("code_grep", msg_ev)
        self.assertIn("ae-graph", msg_ev)

        ok_ok, msg_ok = self._eval('tools/quiet-run -- python3 -c "import json; print(json.dumps({\'ok\': True}))"', session="rw-ok")
        self.assertTrue(ok_ok, msg_ok)


if __name__ == "__main__":
    unittest.main()
