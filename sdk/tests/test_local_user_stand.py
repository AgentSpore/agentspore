"""Keep the opt-in stand aligned with SDK tool names and Flyway history in offline CI."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from integration.user_registry import matches_registry
from integration.user_stand import OwnedStand
from mcp.client import Client

from agentspore_sdk.mcp_server import EventBridge, _make_server


async def test_stand_registry_matches_local_server():
    bridge = EventBridge("af_synthetic", "https://example.test", 4)
    try:
        async with Client(_make_server(bridge)) as client:
            names = [tool.name for tool in (await client.list_tools()).tools]
    finally:
        await bridge.close()
    assert matches_registry(names)
    assert not matches_registry(names[:-1])
    assert not matches_registry([*names, names[0]])
    assert not matches_registry([*names[:-1], "agentspore_unknown"])


def test_stand_checks_script_identity_across_collations(tmp_path: Path):
    scripts = ["V1__one.sql", "V10__ten.sql", "R__repeat.sql"]
    migrations = tmp_path / "db/migrations"
    migrations.mkdir(parents=True)
    for name in scripts:
        (migrations / name).touch()
    stand = OwnedStand(tmp_path, Path("python"), "unix:///unused", tmp_path)
    with patch.object(stand, "_docker", side_effect=["t|t", json.dumps(scripts)]):
        stand._schema("unused", tmp_path)
    assert stand.schema_proof["scripts_match"]
    for bad in (scripts[:-1], [*scripts[:-1], scripts[0]], [*scripts, "V2__extra.sql"]):
        with (
            patch.object(stand, "_docker", side_effect=["t|t", json.dumps(bad)]),
            pytest.raises(RuntimeError, match="history differs"),
        ):
            stand._schema("unused", tmp_path)
