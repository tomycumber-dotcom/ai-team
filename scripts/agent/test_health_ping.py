import unittest

from health_ping import format_team_ping


class TestFormatTeamPing(unittest.TestCase):
    def test_strips_surrounding_whitespace(self):
        self.assertEqual(format_team_ping(" demo "), "ok:demo")

    def test_empty_or_whitespace_name_falls_back_to_default(self):
        self.assertEqual(format_team_ping(""), "ok:ai-team")
        self.assertEqual(format_team_ping("   "), "ok:ai-team")
        self.assertEqual(format_team_ping(), "ok:ai-team")


if __name__ == "__main__":
    unittest.main()
