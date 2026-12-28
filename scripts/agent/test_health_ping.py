\"\"\"Unit tests for health_ping module.\"\"\"

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from scripts.agent.health_ping import format_team_ping


class TestHealthPing(unittest.TestCase):
    """Test cases for format_team_ping."""

    def test_normal_name_with_spaces(self):
        """Passing a normal name with spaces (e.g. ' demo ') returns 'ok:demo'."""
        self.assertEqual(format_team_ping(" demo "), "ok:demo")

    def test_empty_or_whitespace_only(self):
        """Passing empty text or spaces only returns 'ok:ai-team'."""
        self.assertEqual(format_team_ping(""), "ok:ai-team")
        self.assertEqual(format_team_ping("   "), "ok:ai-team")
        self.assertEqual(format_team_ping(None), "ok:ai-team")


if __name__ == "__main__":
    unittest.main()
