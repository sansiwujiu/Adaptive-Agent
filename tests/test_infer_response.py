import unittest

from infer import ResponseContentError, extract_response_content


class InferResponseTest(unittest.TestCase):
    def test_openai_choices_content(self):
        result = {
            "choices": [
                {
                    "message": {
                        "content": "Action:\nclick(point='241 39')",
                    },
                },
            ],
        }
        self.assertEqual(
            extract_response_content(result),
            "Action:\nclick(point='241 39')",
        )

    def test_direct_content(self):
        self.assertEqual(
            extract_response_content({"content": "direct response"}),
            "direct response",
        )

    def test_error_response_raises_readable_failure(self):
        with self.assertRaisesRegex(ResponseContentError, "bad request"):
            extract_response_content({"error": {"message": "bad request"}})


if __name__ == "__main__":
    unittest.main()
