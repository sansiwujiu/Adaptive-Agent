import unittest

from utils.ui_tars_utils import parse_action_to_adb


class UiTarsUtilsTest(unittest.TestCase):
    def test_click_point_space_pair(self):
        self.assertEqual(
            parse_action_to_adb("click(point='241 39')"),
            "adb shell input tap 241 39",
        )

    def test_click_point_tag_space_pair(self):
        self.assertEqual(
            parse_action_to_adb("click(point='<point>241 39</point>')"),
            "adb shell input tap 241 39",
        )

    def test_click_comma_pair_still_supported(self):
        self.assertEqual(
            parse_action_to_adb("click(241,39)"),
            "adb shell input tap 241 39",
        )

    def test_invalid_action_returns_none(self):
        self.assertIsNone(parse_action_to_adb("click(point='settings')"))


if __name__ == "__main__":
    unittest.main()
