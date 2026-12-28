"""Unit tests for :func:`health_ping.format_team_ping` (two cases only).

Run either as::

    python -m unittest test_health_ping -v      # from scripts/agent
    python scripts/agent/test_health_ping.py    # from the repository root

Self-contained: no fixtures, no network, no environment variables.
"""

import unittest

try:  # package-style import (scripts.agent.test_health_ping)
    from .health_ping import format_team_ping
except ImportError:  # direct / top-level module execution
    from health_ping import format_team_ping


class FormatTeamPingTests(unittest.TestCase):
    def test_strips_surrounding_whitespace(self):
        self.assertEqual(format_team_ping(" demo "), "ok:demo")

    def test_empty_and_whitespace_only_fall_back_to_default(self):
        self.assertEqual(format_team_ping(""), "ok:ai-team")
        self.assertEqual(format_team_ping("   "), "ok:ai-team")


if __name__ == "__main__":
    unittest.main()
