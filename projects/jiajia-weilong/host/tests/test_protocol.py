from __future__ import annotations

import unittest

from pallet_host.protocol import load_protocol_commands


class ProtocolCommandTests(unittest.TestCase):
    def test_partial_configuration_uses_defaults(self) -> None:
        commands = load_protocol_commands({"protocol_commands": {"vision_photo": "PHOTO"}})
        self.assertEqual(commands["vision_photo"], "PHOTO")
        self.assertEqual(commands["robot_picked"], "PICKED")

    def test_command_cannot_contain_protocol_separator(self) -> None:
        with self.assertRaisesRegex(ValueError, "不能包含"):
            load_protocol_commands({"protocol_commands": {"robot_picked": "PICKED,BOX"}})

    def test_commands_on_same_connection_must_be_unique(self) -> None:
        with self.assertRaisesRegex(ValueError, "不能重复"):
            load_protocol_commands(
                {
                    "protocol_commands": {
                        "robot_picked": "DONE",
                        "robot_placed": "done",
                    }
                }
            )


if __name__ == "__main__":
    unittest.main()
