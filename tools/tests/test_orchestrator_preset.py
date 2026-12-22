"""Static preset regression only; no claim about agent behavior or live settings."""
import unittest
from pathlib import Path

try:
    import tomllib
except ImportError:
    tomllib = None

ROOT = Path(__file__).resolve().parents[2]
PRESET = ROOT / "configs" / "codex" / "efficient-local.config.toml"


@unittest.skipIf(tomllib is None, "TOML parsing requires Python 3.12+")
class OrchestratorPresetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with PRESET.open("rb") as stream:
            cls.config = tomllib.load(stream)

    def test_no_hardcoded_root_or_worker_model_defaults(self):
        self.assertNotIn("model", self.config)
        self.assertNotIn("model_reasoning_effort", self.config)
        agents = self.config["agents"]
        self.assertNotIn("default_subagent_model", agents)
        self.assertNotIn("default_subagent_reasoning_effort", agents)

    def test_explicit_worker_routing_remains_available_in_preset(self):
        self.assertTrue(self.config["agents"]["enabled"])
        native = self.config["features"]["multi_agent_v2"]
        self.assertTrue(native["enabled"])
        self.assertTrue(native["expose_spawn_agent_model_overrides"])
        self.assertIsInstance(native["multi_agent_mode_hint_text"], str)

    def test_effort_preset_does_not_install_permission_overrides(self):
        for key in ("approval_policy", "sandbox_mode"):
            self.assertNotIn(key, self.config)
        self.assertEqual(self.config["service_tier"], "default")


if __name__ == "__main__":
    unittest.main()
