"""Focused unittest coverage for ``scripts/agent/health_ping.py``.

Exactly two test cases are defined, matching the requested minimal scope:

1. A normal name surrounded by whitespace is stripped and echoed back.
2. An empty or whitespace-only name falls back to the default label.

Run only this file (no full-repo discovery):

    python -m unittest discover -s scripts/agent -p "test_health_ping.py"
"""

import unittest

from health_ping import format_team_ping


class TestFormatTeamPing(unittest.TestCase):
    """Two-case acceptance coverage for :func:`format_team_ping`."""

    def test_normal_name_with_spaces_is_stripped(self) -> None:
        self.assertEqual(format_team_ping(" demo "), "ok:demo")

    def test_empty_or_whitespace_name_falls_back_to_default(self) -> None:
        self.assertEqual(format_team_ping(""), "ok:ai-team")
        self.assertEqual(format_team_ping("   "), "ok:ai-team")
        self.assertEqual(format_team_ping(), "ok:ai-team")


if __name__ == "__main__":
    unittest.main()
