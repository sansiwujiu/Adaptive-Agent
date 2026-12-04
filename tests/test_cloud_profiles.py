import os
import unittest
from unittest.mock import patch

from config import ConfigLoader


class CloudProfileSelectionTest(unittest.TestCase):
    def setUp(self):
        self.config = ConfigLoader("config.yaml")

    def test_deepseek_profile_is_selectable(self):
        self.config.set_llm_profile("deepseek")
        resolved = self.config.get_llm_config()
        self.assertEqual(resolved["profile_name"], "deepseek")
        self.assertEqual(resolved["model_name"], "deepseek-v4-pro")
        self.assertEqual(
            resolved["api_url"],
            "https://api.deepseek.com/chat/completions",
        )
        self.assertFalse(resolved["supports_vision"])
        self.assertEqual(resolved["max_tokens"], 16384)
        self.assertEqual(resolved["cloud_wait_budget_seconds"], 120)
        self.assertEqual(resolved["extra_body"]["reasoning_effort"], "high")
        self.assertEqual(resolved["extra_body"]["thinking"]["type"], "enabled")
        self.assertEqual(
            resolved["extra_body"]["response_format"]["type"], "json_object"
        )

    def test_deepseek_uses_its_own_api_key(self):
        self.config.set_llm_profile("deepseek")
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}, clear=False):
            self.assertEqual(self.config.get_llm_api_key(), "test-key")

    def test_unknown_profile_has_available_profile_names(self):
        self.config.set_llm_profile("missing")
        with self.assertRaisesRegex(ValueError, "deepseek"):
            self.config.get_llm_config()

    def test_cloud_profile_prefers_new_environment_name_with_legacy_fallback(self):
        with patch.dict(os.environ, {"ECOAGENT_CLOUD_PROFILE": "deepseek"}, clear=True):
            self.assertEqual(self.config.get_llm_config()["profile_name"], "deepseek")
            os.environ["ADAPTIVE_AGENT_CLOUD_PROFILE"] = "qwen3_14b"
            self.assertEqual(self.config.get_llm_config()["profile_name"], "qwen3_14b")
            self.config.set_llm_profile("gpt4o")
            self.assertEqual(self.config.get_llm_config()["profile_name"], "gpt4o")


if __name__ == "__main__":
    unittest.main()
