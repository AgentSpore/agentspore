"""Backend partition and merge gates, without Docker or pytest dependencies."""

import sys
import unittest
from pathlib import Path
from typing import TypedDict

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from backend_ci import assign, verify


class ShardReport(TypedDict):
    collection: dict[str, list[int | str]]
    selected: list[str]
    starts: int
    passed: int


class BackendCI(unittest.TestCase):
    def setUp(self):
        self.modules: dict[str, list[int | str]] = {
            f"test_{i}.py": [i + 1, str(i)] for i in range(10)
        }
        groups = assign(self.modules, {})
        self.reports = [
            ShardReport(
                collection=self.modules.copy(), selected=sorted(group), starts=6, passed=100
            )
            for group in groups
        ]
        self.floor = {"container_starts": 23, "tier_passed": 393}

    def test_partition(self):
        groups = assign(self.modules, {m: 1000 if m == "test_1.py" else 1 for m in self.modules})
        self.assertIn({"test_1.py"}, groups)
        self.assertEqual(sum(map(len, groups)), len(self.modules))
        self.assertEqual(set.union(*groups), set(self.modules))
        verify(self.reports, self.floor)

    def test_equal_timings_keep_baseline_order_when_a_module_moves(self):
        names = list(self.modules)
        weights = dict.fromkeys(names, 1.0)
        expected = assign(self.modules, weights)
        moved = {names[-1]: "remote_mcp/test_9.py"}
        renamed = {moved.get(k, k): v for k, v in self.modules.items()}
        updated = {moved.get(k, k): v for k, v in weights.items()}
        actual = assign(dict(reversed(renamed.items())), updated)
        self.assertEqual(actual, [{moved.get(k, k) for k in group} for group in expected])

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
