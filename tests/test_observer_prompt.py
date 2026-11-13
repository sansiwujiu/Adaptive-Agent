import json
import unittest

from agent.eco import ECO


class ObserverPromptTest(unittest.TestCase):
    def test_precondition_prompt_retries_once_after_malformed_json(self):
        agent = ECO.__new__(ECO)
        prompts = []
        responses = iter(
            [
                '{"met": true "confidence": 0.9, "evidence": []}',
                '{"met": false, "confidence": 0.8, "evidence": ["Launcher not visible"]}',
            ]
        )

        def fake_infer(prompt, images, purpose="summary"):
            prompts.append(prompt)
            return next(responses)

        agent._infer_observer_text = fake_infer
        result = agent._validate_observer_preconditions(
            "image",
            ["Launcher visible"],
            "unknown",
        )

        self.assertEqual(len(prompts), 2)
        self.assertIn("exactly one valid JSON object", prompts[0])
        self.assertIn("previous response was not valid JSON", prompts[1])
        self.assertFalse(result["met"])
        self.assertEqual(result["confidence"], 0.8)

    def test_precondition_prompt_does_not_retry_valid_json(self):
        agent = ECO.__new__(ECO)
        calls = []

        def fake_infer(prompt, images, purpose="summary"):
            calls.append(prompt)
            return '{"met": true, "confidence": 1.0, "evidence": ["Launcher"]}'

        agent._infer_observer_text = fake_infer
        result = agent._validate_observer_preconditions(
            "image",
            ["Launcher visible"],
            "Launcher",
        )

        self.assertEqual(len(calls), 1)
        self.assertTrue(result["met"])

    def test_transition_prompt_requires_one_strict_json_object(self):
        agent = ECO.__new__(ECO)
        captured = {}

        def fake_infer(prompt, images, purpose="summary"):
            captured["prompt"] = prompt
            return json.dumps(
                {
                    "before_ui_summary": "App drawer",
                    "after_ui_summary": "Settings",
                    "action_result": "SUCCESS",
                    "ui_changed": True,
                    "step_progress": "STEP_COMPLETED",
                    "task_progress": "TASK_COMPLETED",
                    "evidence": ["Settings title"],
                    "confidence": 0.99,
                    "uncertainty_reason": None,
                }
            )

        agent._infer_observer_text = fake_infer
        result = agent._infer_transition_observation(
            "before-image",
            "after-image",
            "Tap Settings",
            "Settings opens",
            task_goal="Open Settings",
        )

        prompt = captured["prompt"]
        self.assertIn("Return exactly one valid JSON object and nothing else", prompt)
        self.assertIn("Do not use Markdown fences, XML tags, analysis", prompt)
        self.assertIn('"before_ui_summary"', prompt)
        self.assertIn('"uncertainty_reason": null', prompt)
        self.assertIn("selectable row, tile, search", prompt)
        self.assertIn("does not prove that", prompt)
        self.assertEqual(result["action_result"], "SUCCESS")


if __name__ == "__main__":
    unittest.main()
