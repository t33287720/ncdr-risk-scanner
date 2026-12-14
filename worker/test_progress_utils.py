# coding: utf-8
import unittest
from progress_utils import build_progress, should_write


class ProgressTest(unittest.TestCase):
    def test_eta_estimate(self):
        self.assertEqual(build_progress(10, 40, 20), {'done': 10, 'total': 40, 'eta': 60})

    def test_no_eta_before_first(self):
        self.assertIsNone(build_progress(0, 40, 5)['eta'])

    def test_finished(self):
        self.assertEqual(build_progress(40, 40, 80)['eta'], 0)

    def test_should_write(self):
        self.assertFalse(should_write(0, 12))
        self.assertFalse(should_write(3, 12))
        self.assertTrue(should_write(5, 12))
        self.assertTrue(should_write(12, 12))


if __name__ == '__main__':
    unittest.main()
