"""Unit tests for demo.text_badge.format_badge."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from text_badge import format_badge


class FormatBadgeTests(unittest.TestCase):
    def test_padded_label_is_normalized(self):
        self.assertEqual(format_badge("  OK  "), "[ok]")

    def test_blank_labels_fall_back_to_ready(self):
        self.assertEqual(format_badge(""), "[ready]")
        self.assertEqual(format_badge("   "), "[ready]")


if __name__ == "__main__":
    unittest.main()
