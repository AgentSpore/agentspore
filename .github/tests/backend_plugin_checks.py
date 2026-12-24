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
        self.start_mock = self.enterContext(patch.object(DockerContainer, "start"))
        sys.modules.pop("ci_tier_plugin", None)
        self.addCleanup(sys.modules.pop, "ci_tier_plugin", None)
        import ci_tier_plugin as plugin

        self.plugin = plugin
        self.module = "tests/test_example.py"
        self.node = self.module + "::test_db"
        os.environ["PYTEST_CURRENT_TEST"] = self.node + " (setup)"
        plugin.COLLECTION[self.module].append(self.node)
        plugin.SELECTED.add(self.module)

    def report_skip(self, reason):
        from types import SimpleNamespace

        self.plugin.pytest_runtest_logreport(
            SimpleNamespace(
                nodeid=self.node,
                duration=0,
                when="setup",
                skipped=True,
                longrepr=("example.py", 1, f"Skipped: {reason}"),
            )
        )

    def test_unavailable_skip_after_failed_start(self):
        p = self.plugin
        self.start_mock.side_effect = RuntimeError("Docker unavailable")
        with self.assertRaises(RuntimeError):
            p.start(None)
        self.assertFalse(p.STARTS)
        self.report_skip("Docker unavailable")
        with self.assertRaisesRegex(p.pytest.UsageError, "Backend unavailable"):
            p.pytest_sessionfinish(None, 0)
        self.assertFalse(list(Path(self.folder).iterdir()))

    def test_required_dependency_skip_before_start_rejects_receipt(self):
        self.report_skip("testcontainers + DOCKER_HOST required")
        with self.assertRaisesRegex(self.plugin.pytest.UsageError, "Backend unavailable"):
            self.plugin.pytest_sessionfinish(None, 0)
        self.assertFalse(list(Path(self.folder).iterdir()))

    def test_docker_cli_skip_without_start_rejects_receipt(self):
        for reason in (
            "no Docker daemon answers /_ping on /var/run/docker.sock",
            "docker or registry image or port 5000 unavailable",
        ):
            with self.subTest(reason):
                self.plugin.UNAVAILABLE.clear()
                self.plugin.REQUIRES_BACKEND.clear()
                self.plugin.EXECUTED.clear()
                self.report_skip(reason)
                with self.assertRaisesRegex(self.plugin.pytest.UsageError, "Backend unavailable"):
                    self.plugin.pytest_sessionfinish(None, 0)

    def test_optional_runtime_skip_allows_receipt(self):
        self.report_skip("runsc is not registered on this daemon")
        self.plugin.pytest_sessionfinish(None, 0)
        self.assertTrue((Path(self.folder) / "shard-0.json").is_file())

    def test_docker_skip_before_later_start_in_same_module(self):
        self.report_skip("Docker unavailable")
        self.plugin.start(None)
        with self.assertRaisesRegex(self.plugin.pytest.UsageError, "Backend unavailable"):
            self.plugin.pytest_sessionfinish(None, 0)

    def test_incomplete_execution(self):
        with self.assertRaisesRegex(self.plugin.pytest.UsageError, "Incomplete"):
            self.plugin.pytest_sessionfinish(None, 0)

    def test_failed_process_writes_no_receipt(self):
        self.plugin.pytest_sessionfinish(None, 1)
        self.assertFalse(list(Path(self.folder).iterdir()))
