import unittest

from pallet_host.protocol import algorithm_failure_message


class AlgorithmFailureMessageTests(unittest.TestCase):
    def test_all_known_reason_codes_keep_code_and_add_chinese_message(self) -> None:
        reason_codes = (
            "no_order",
            "no_new_order",
            "invalid_format",
            "result_locked",
            "file_unstable",
            "order_changed",
            "optimize_error",
            "export_error",
            "input_error",
            "unknown_command",
            "internal_error",
        )

        for reason_code in reason_codes:
            with self.subTest(reason_code=reason_code):
                message = algorithm_failure_message(reason_code)
                self.assertIn(reason_code, message)
                self.assertNotEqual(message, reason_code)

    def test_unknown_reason_is_preserved(self) -> None:
        self.assertEqual(
            algorithm_failure_message("future_error"),
            "future_error",
        )


if __name__ == "__main__":
    unittest.main()
