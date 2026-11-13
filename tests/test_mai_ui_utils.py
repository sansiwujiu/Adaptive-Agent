import unittest
from unittest.mock import patch

from utils import mai_ui_utils


class MaiUiUtilsTest(unittest.TestCase):
    def test_type_argv_escapes_apostrophe_without_posix_quote_fragments(self):
        argv = mai_ui_utils.parse_action_to_adb_argv(
            {
                "action": "type",
                "text": "We will explore team roles. Let's be punctual.",
            }
        )
        self.assertEqual(argv[:4], ["adb", "shell", "input", "text"])
        self.assertEqual(
            argv[4],
            "We%swill%sexplore%steam%sroles.%sLet\\'s%sbe%spunctual.",
        )
        self.assertNotIn("'\"'\"'", argv[4])

    def test_open_settings_uses_android_settings_intent(self):
        command = mai_ui_utils.parse_action_to_adb(
            {"action": "open", "text": "Settings"}
        )
        self.assertEqual(command, "adb shell am start -a android.settings.SETTINGS")

    def test_unknown_app_label_is_not_used_as_package_name(self):
        self.assertIsNone(
            mai_ui_utils.parse_action_to_adb(
                {"action": "open", "text": "Unknown Friendly Label"}
            )
        )

    @patch("utils.mai_ui_utils.get_screen_size", return_value=(1080, 2400))
    def test_up_swipe_near_bottom_is_clamped_to_safe_screen_bounds(self, _screen_size):
        command = mai_ui_utils.parse_action_to_adb(
            {"action": "swipe", "direction": "up", "coordinate": [505, 862]}
        )
        self.assertEqual(command, "adb shell input swipe 545 2280 545 1710 300")

    @patch("utils.mai_ui_utils.get_screen_size", return_value=(1080, 2400))
    def test_horizontal_swipe_near_edge_is_clamped(self, _screen_size):
        command = mai_ui_utils.parse_action_to_adb(
            {"action": "swipe", "direction": "left", "coordinate": [990, 500]}
        )
        self.assertEqual(command, "adb shell input swipe 1026 1201 666 1201 300")


if __name__ == "__main__":
    unittest.main()
