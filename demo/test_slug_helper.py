import unittest
from demo.slug_helper import make_slug

class TestSlugHelper(unittest.TestCase):
    def test_make_slug_standard(self):
        self.assertEqual(make_slug("  Hello World  "), "hello-world")

    def test_make_slug_empty_or_whitespace(self):
        self.assertEqual(make_slug(""), "item")
        self.assertEqual(make_slug("   "), "item")

if __name__ == "__main__":
    unittest.main()
