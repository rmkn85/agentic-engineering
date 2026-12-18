"""Tests for tools/adopt_efficiency.py 4-host installer and preservation."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import adopt_efficiency  # noqa: E402


class AdoptEfficiencyTests(unittest.TestCase):
    def test_installs_all_four_hosts_preserves_existing_guards_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            repo = ws / "sample-project"
            repo.mkdir()
            (repo / ".git").mkdir()
            (repo / ".codex").mkdir()
            (repo / ".codex" / "hooks.json").write_text(json.dumps({
                "hooks": {
                    "SessionStart": [{
                        "hooks": [
                            {"type": "command", "command": "python3 old/agent_hooks.py --host codex --event start"},
                            {"type": "command", "command": "echo custom-codex-start"},
                        ],
                    }],
                    "PreToolUse": [{
                        "matcher": "^Bash$",
                        "hooks": [{"type": "command", "command": "exec \"$root/scripts/agent-cmd-guard.sh\" --hook", "timeout": 5}],
                    }]
                }
            }), encoding="utf-8")
            (repo / ".claude").mkdir()
            (repo / ".claude" / "settings.json").write_text(json.dumps({
                "permissions": {"allow": ["Bash(make check)"]}
            }), encoding="utf-8")

            check_before = adopt_efficiency.adopt(repo, check_only=True)
            self.assertTrue(check_before["drifted"])

            res = adopt_efficiency.adopt(repo)
            self.assertEqual(set(res["hosts"]), {"antigravity", "claude", "codex", "cursor"})
            self.assertTrue((repo / ".agents" / "hooks.json").is_file())
            self.assertTrue((repo / ".cursor" / "hooks.json").is_file())

            codex = json.loads((repo / ".codex" / "hooks.json").read_text(encoding="utf-8"))
            pre_cmds = [h["command"] for h in codex["hooks"]["PreToolUse"][0]["hooks"]]
            self.assertTrue(any("agent_hooks.py" in c for c in pre_cmds))
            self.assertTrue(any("agent-cmd-guard.sh" in c for c in pre_cmds))
            start_cmds = [h["command"] for g in codex["hooks"]["SessionStart"] for h in g["hooks"]]
            self.assertTrue(any("agent_hooks.py" in c for c in start_cmds))
            self.assertIn("echo custom-codex-start", start_cmds)

            claude = json.loads((repo / ".claude" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(claude["permissions"]["allow"], ["Bash(make check)"])
            self.assertIn("PostToolUse", claude["hooks"])

            self.assertIn(".agent-cache/", (repo / ".gitignore").read_text(encoding="utf-8"))

            check_after = adopt_efficiency.adopt(repo, check_only=True)
            self.assertFalse(check_after["drifted"])
            self.assertEqual(check_after["changed"], [])


if __name__ == "__main__":
    unittest.main()
