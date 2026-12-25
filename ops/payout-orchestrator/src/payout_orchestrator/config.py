"""Tick configuration from a TOML or JSON file; every identifier is a placeholder in the example."""

import json
import re
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any


class ConfigError(Exception):
    """Config file missing keys, carrying unknown keys or holding out-of-range values."""


@dataclass(frozen=True)
class Config:
    """Validated tick settings; `per_tick` bounds intents acted on, not rows fetched."""

    container: str
    worker_id: str
    handoff_dir: Path
    journal_path: Path
    pause_path: Path
    per_tick: int
    container_request_dir: str = "/run/payout"
    lease_ttl_seconds: int = 300
    step_timeout_seconds: int = 60
    max_resends: int = 2
    container_python: str = "/app/.venv/bin/python"
    review_only: bool = False

    @property
    def lock_path(self) -> Path:
        return self.journal_path.with_suffix(".lock")


REQUIRED = ("container", "worker_id", "handoff_dir", "journal_path", "pause_path", "per_tick")
PYTHON_PATH = re.compile(r"/[A-Za-z0-9._/+-]+")
PATHS = ("handoff_dir", "journal_path", "pause_path")
UUID_TEXT = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _unique_options(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    options = dict(pairs)
    if len(options) != len(pairs):
        raise ConfigError("duplicate config option")
    return options


def _read_options(path: Path, names: set[str], required: tuple, paths: tuple) -> dict[str, Any]:
    """Parse TOML or JSON; unknown or missing keys fail closed."""
    raw = Path(path).read_bytes()
    body = (
        json.loads(raw, object_pairs_hook=_unique_options)
        if str(path).endswith(".json")
        else tomllib.loads(raw.decode())
    )
    if not isinstance(body, dict) or not set(required) <= body.keys() or not body.keys() <= names:
        raise ConfigError("config keys")
    return {k: Path(v) if k in paths else v for k, v in body.items()}


def load_config(path: Path) -> Config:
    """Parse the file; unknown or missing keys and bad ranges fail closed."""
    names = {field.name for field in fields(Config)}
    config = Config(**_read_options(path, names, REQUIRED, PATHS))
    if type(config.review_only) is not bool:
        raise ConfigError("review_only")
    if not (1 <= config.per_tick <= 1000 and 1 <= config.lease_ttl_seconds <= 300):
        raise ConfigError("config range")
    if not isinstance(config.container_python, str) or not PYTHON_PATH.fullmatch(
        config.container_python
    ):
        raise ConfigError("config container_python")
    if config.max_resends < 0 or config.step_timeout_seconds < 1:
        raise ConfigError("config range")
    return config


@dataclass(frozen=True)
class PilotConfig:
    """Settings of the manual USDT pilot; its lock and pause file are never the tick's."""

    container: str
    worker_id: str
    input_dir: Path
    output_dir: Path
    pause_path: Path
    lock_path: Path
    container_request_dir: str = "/run/payout"
    step_timeout_seconds: int = 60
    reconcile_wait_seconds: int = 180
    reconcile_interval_seconds: int = 5
    container_python: str = "/app/.venv/bin/python"


PILOT_PATHS = ("input_dir", "output_dir", "pause_path", "lock_path")
PILOT_REQUIRED = ("container", "worker_id", *PILOT_PATHS)


def load_pilot_config(path: Path) -> PilotConfig:
    names = {field.name for field in fields(PilotConfig)}
    config = PilotConfig(**_read_options(path, names, PILOT_REQUIRED, PILOT_PATHS))
    if not isinstance(config.container, str) or not config.container:
        raise ConfigError("container")
    if not isinstance(config.worker_id, str) or not UUID_TEXT.fullmatch(config.worker_id):
        raise ConfigError("worker_id")
    for value in (config.container_python, config.container_request_dir):
        if not isinstance(value, str) or not PYTHON_PATH.fullmatch(value):
            raise ConfigError("config container path")
    timings = (config.step_timeout_seconds, config.reconcile_wait_seconds)
    if min(*timings, config.reconcile_interval_seconds) < 1:
        raise ConfigError("config range")
    return config
