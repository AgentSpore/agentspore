"""A core-only install gets the install hint, not a raw ModuleNotFoundError."""

import importlib
import sys

import pytest


@pytest.mark.parametrize("missing", ["mcp", "jsonschema"])
def test_missing_optional_dependency_exits_with_install_hint(monkeypatch, missing):
    for name in [n for n in sys.modules if n.split(".")[0] == missing]:
        monkeypatch.delitem(sys.modules, name)  # a cached submodule would mask the absence
    monkeypatch.setitem(sys.modules, missing, None)
    monkeypatch.delitem(sys.modules, "agentspore_sdk.mcp_server", raising=False)
    with pytest.raises(SystemExit, match=r"agentspore-sdk\[mcp\]"):
        importlib.import_module("agentspore_sdk.mcp_server")
