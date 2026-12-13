"""Backend partition and merge gates, without Docker or pytest dependencies."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from backend_ci import assign, verify


class BackendCI(unittest.TestCase):
    def setUp(self):
        self.modules = {f"test_{i}.py": [i + 1, str(i)] for i in range(10)}
        groups = assign(self.modules, {})
        self.reports = [
            dict(collection=self.modules.copy(), selected=sorted(group), starts=6, passed=100)
            for group in groups
        ]
        self.floor = {"container_starts": 23, "tier_passed": 393}

    def test_partition(self):
        groups = assign(self.modules, {m: 1000 if m == "test_1.py" else 1 for m in self.modules})
        self.assertIn({"test_1.py"}, groups)
        self.assertEqual(sum(map(len, groups)), len(self.modules))
        self.assertEqual(set.union(*groups), set(self.modules))
        verify(self.reports, self.floor)

    def test_missing_group(self):
        with self.assertRaises(ValueError):
            verify(self.reports[:-1], self.floor)

    def test_duplicate(self):
        self.reports[0]["selected"].extend(self.reports[1]["selected"])
        with self.assertRaises(ValueError):
            verify(self.reports, self.floor)

    def test_missing_module(self):
        self.reports[0]["selected"].pop()
        with self.assertRaises(ValueError):
            verify(self.reports, self.floor)

    def test_collection_drift(self):
        self.reports[0]["collection"]["test_1.py"] = [2, "changed"]
        with self.assertRaises(ValueError):
            verify(self.reports, self.floor)

    def test_floors(self):
        for key in ("starts", "passed"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify([{**self.reports[0], key: 0}, *self.reports[1:]], self.floor)

    def test_empty_shard(self):
        self.reports[0]["selected"] = []
        with self.assertRaises(ValueError):
            verify(self.reports, self.floor)
