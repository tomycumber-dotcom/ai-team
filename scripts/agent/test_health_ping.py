import sys
import os
import unittest

# Defensive import fallback
try:
    from .health_ping import format_team_ping
except ImportError:
    current_dir = os.path.dirname(os.path.abspath(__file__))
    if current_dir not in sys.path:
        sys.path.insert(0, current_dir)
    from health_ping import format_team_ping


class HealthPingTests(unittest.TestCase):
    """Unit tests for format_team_ping."""

    def test_name_with_surrounding_whitespace_returns_ok_demo(self):
        self.assertEqual(format_team_ping(" demo "), "ok:demo")

    def test_empty_or_whitespace_returns_default(self):
        self.assertEqual(format_team_ping(""), "ok:ai-team")
        self.assertEqual(format_team_ping("   "), "ok:ai-team")


if __name__ == "__main__":
    unittest.main()
