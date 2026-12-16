import unittest
from heideng_merchant.inventory import coverage


class TestCoverage(unittest.TestCase):
    def test_partial_and_order(self):
        res = coverage(["A", "B", "C"], ["C", "A"], ["A"])
        self.assertEqual(res, {"missing": ["B"], "pending": ["C"], "complete": False})

    def test_complete_and_empty_confirmed(self):
        self.assertEqual(
            coverage(["A", "B"], ["A", "B"], ["B", "A"]),
            {"missing": [], "pending": [], "complete": True},
        )
        self.assertEqual(
            coverage(["A", "B"], ["A"], []),
            {"missing": ["B"], "pending": ["A"], "complete": False},
        )

    def test_generators(self):
        res = coverage((x for x in ("A", "B", "C")), (x for x in ("A", "C")), (x for x in ("C",)))
        self.assertEqual(res, {"missing": ["B"], "pending": ["A"], "complete": False})

    def test_invalid_inputs(self):
        cases = [
            ([], ["A"], []),
            (["A"], [], []),
            (["A", " "], ["A"], []),
            (["A", "A"], ["A"], []),
            (["A"], ["B"], []),
            (["A", "B"], ["A"], ["B"]),
        ]
        for avail, req, conf in cases:
            with self.assertRaises(ValueError):
                coverage(avail, req, conf)
