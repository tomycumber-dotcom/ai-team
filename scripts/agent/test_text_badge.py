import unittest
from scripts.agent.text_badge import format_badge

class TestTextBadge(unittest.TestCase):
    def test_format_badge_ok(self):
        self.assertEqual(format_badge("  OK  "), "[ok]")

    def test_format_badge_empty(self):
        self.assertEqual(format_badge(""), "[ready]")
        self.assertEqual(format_badge("   "), "[ready]")

if __name__ == "__main__":
    unittest.main()
