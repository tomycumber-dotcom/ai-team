import unittest

class TestTextBadge(unittest.TestCase):
    def test_ok(self):
        from demo.text_badge import format_badge
        self.assertEqual(format_badge("  OK  "), "[ok]")

    def test_empty(self):
        from demo.text_badge import format_badge
        self.assertEqual(format_badge(""), "[ready]")
        self.assertEqual(format_badge("   "), "[ready]")

if __name__ == "__main__":
    unittest.main()
