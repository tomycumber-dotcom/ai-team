"""Unit tests for the text_badge helper."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:  # pragma: no cover - import shim for alternate invocation styles
    from text_badge import format_badge
except ImportError:  # pragma: no cover
    from scripts.agent.text_badge import format_badge


class FormatBadgeTests(unittest.TestCase):
    def test_strips_and_lowercases(self):
        self.assertEqual(format_badge("  OK  "), "[ok]")

    def test_empty_and_whitespace_fall_back_to_ready(self):
        self.assertEqual(format_badge(""), "[ready]")
        self.assertEqual(format_badge("   "), "[ready]")


if __name__ == "__main__":
    unittest.main()
