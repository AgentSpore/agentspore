"""Run with the backend dev environment. SDK routing tests use stdlib only."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))


class PluginTests(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        from unittest.mock import patch

        from testcontainers.core.container import DockerContainer

        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, CI_SHARD="0", RUNNER_TEMP=self.folder))
        self.enterContext(patch.object(DockerContainer, "start"))
        sys.modules.pop("ci_tier_plugin", None)
        self.addCleanup(sys.modules.pop, "ci_tier_plugin", None)
        import ci_tier_plugin as plugin

        self.plugin = plugin
        self.module = "tests/test_example.py"
        self.node = self.module + "::test_db"
        os.environ["PYTEST_CURRENT_TEST"] = self.node + " (setup)"
        plugin.COLLECTION[self.module].append(self.node)
        plugin.SELECTED.add(self.module)

    def test_unavailable_skip_after_failed_start(self):
        from types import SimpleNamespace

        p = self.plugin
        p._start.side_effect = RuntimeError("Docker unavailable")
        with self.assertRaises(RuntimeError):
            p.start(None)
        self.assertFalse(p.STARTS)
        p.pytest_runtest_logreport(
            SimpleNamespace(
                nodeid=self.node,
                duration=0,
                when="setup",
                skipped=True,
                longrepr=("example.py", 1, "Skipped: Docker unavailable"),
            )
        )
        with self.assertRaisesRegex(p.pytest.UsageError, "Backend unavailable"):
            p.pytest_sessionfinish(None, 0)
        self.assertFalse(list(Path(self.folder).iterdir()))

    def test_incomplete_execution(self):
        with self.assertRaisesRegex(self.plugin.pytest.UsageError, "Incomplete"):
            self.plugin.pytest_sessionfinish(None, 0)

    def test_failed_process_writes_no_receipt(self):
        self.plugin.pytest_sessionfinish(None, 1)
        self.assertFalse(list(Path(self.folder).iterdir()))
