import unittest
from demo.text_badge import format_badge

class TestTextBadge(unittest.TestCase):
    def test_ok_badge(self):
        self.assertEqual(format_badge("  OK  "), "[ok]")

    def test_empty_badge(self):
        self.assertEqual(format_badge(""), "[ready]")
        self.assertEqual(format_badge("   "), "[ready]")

if __name__ == "__main__":
    unittest.main()
