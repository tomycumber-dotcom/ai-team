import unittest
import sys
import os

# Ensure the demo directory is in the path for imports
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from math_utils import clamp

class TestMathUtils(unittest.TestCase):
    def test_clamp_bounds(self):
        # Test upper bound and lower bound
        self.assertEqual(clamp(5, 0, 3), 3)
        self.assertEqual(clamp(-2, 0, 3), 0)

    def test_clamp_within_range(self):
        # Test value within range
        self.assertEqual(clamp(2, 0, 3), 2)

if __name__ == '__main__':
    unittest.main()
