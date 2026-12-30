import unittest
from demo.math_utils import clamp

class TestClamp(unittest.TestCase):

 def test_clamp_bounds(self):
 self.assertEqual(clamp(5, 0, 3), 3)
 self.assertEqual(clamp(-2, 0, 3), 0)

 def test_clamp_inside(self):
 self.assertEqual(clamp(2, 0, 3), 2)

if __name__ == '__main__':
 unittest.main()
