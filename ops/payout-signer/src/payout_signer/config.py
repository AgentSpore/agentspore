"""Strict configuration and credential loading. Legacy configs select Token-2022."""

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from solders.keypair import Keypair
from solders.pubkey import Pubkey

DEFAULT_ASSET = "token-2022"
SOL_ASSET = "sol"
SOL_MINT = Pubkey.from_string("So11111111111111111111111111111111111111112")
USDT_ASSET = "usdt-solana"
USDT_MINT = Pubkey.from_string("Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB")
MAX_U63 = 2**63 - 1
KILL_SWITCH_KEY = "max_ata_creations_24h"  # 0 turns the create shape off
LIMIT_KEYS = (
    "max_amount_per_transfer",
    "max_amount_per_recipient_24h",
    "max_amount_total_24h",
    "max_transfers_24h",
    "max_ata_creations_24h",
)


class ConfigError(Exception):
    """Configuration or credential is unusable; the message never carries values."""


@dataclass(frozen=True)
class Config:
    keypair_credential: str
    mint: Pubkey
    decimals: int
    pause_file: Path
    ledger_path: Path
    max_amount_per_transfer: int
    max_amount_per_recipient_24h: int
    max_amount_total_24h: int
    max_transfers_24h: int
    max_ata_creations_24h: int
    asset: str = DEFAULT_ASSET
    approval_dir: Path | None = None

    def __post_init__(self) -> None:
        if self.asset == USDT_ASSET:
            if self.mint != USDT_MINT or self.decimals != 6 or self.approval_dir is None:
                raise ConfigError("usdt-solana")
        elif self.asset == SOL_ASSET:
            if self.mint != SOL_MINT or self.decimals != 9 or self.approval_dir is None:
                raise ConfigError("sol")
        elif self.asset != DEFAULT_ASSET or self.mint in (USDT_MINT, SOL_MINT):
            raise ConfigError("asset")

    @property
    def paused(self) -> bool:
        return os.path.lexists(self.pause_file)


def _int(raw: dict, key: str, low: int, high: int) -> int:
    value = raw.get(key)
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(key)
    return value


def _str(raw: dict, key: str) -> str:
    value = raw.get(key)
    if type(value) is not str or not value:
        raise ConfigError(key)
    return value


def _absolute(raw: dict, key: str) -> Path:
    """State paths must not depend on the service's working directory."""
    path = Path(_str(raw, key))
    if not path.is_absolute() or "\x00" in str(path):
        raise ConfigError(key)
    return path


def load_config(path: Path) -> Config:
    """Parse the TOML file; USDT and SOL require approval_dir. Reject unknown keys."""
    try:
        raw = tomllib.loads(Path(path).read_text())
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise ConfigError("unreadable") from None
    raw.setdefault("asset", DEFAULT_ASSET)
    raw.setdefault("approval_dir", None)
    names = {*Config.__dataclass_fields__}
    if set(raw) != names:
        raise ConfigError("keys")
    credential = _str(raw, "keypair_credential")
    if "/" in credential or credential.startswith("."):
        raise ConfigError("keypair_credential")
    try:
        mint = Pubkey.from_string(_str(raw, "mint"))
    except ValueError:
        raise ConfigError("mint") from None
    limits = {
        key: _int(raw, key, 0 if key == KILL_SWITCH_KEY else 1, MAX_U63) for key in LIMIT_KEYS
    }
    if limits["max_ata_creations_24h"] > limits["max_transfers_24h"]:
        raise ConfigError("max_ata_creations_24h")
    return Config(
        keypair_credential=credential,
        asset=_str(raw, "asset"),
        mint=mint,
        decimals=_int(raw, "decimals", 0, 255),
        pause_file=_absolute(raw, "pause_file"),
        ledger_path=_absolute(raw, "ledger_path"),
        approval_dir=_absolute(raw, "approval_dir") if raw["approval_dir"] is not None else None,
        **limits,
    )


def load_keypair(config: Config) -> Keypair:
    """Read the Solana JSON-array keypair from the systemd credentials directory only."""
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory:
        raise ConfigError("credentials")
    try:
        numbers = json.loads((Path(directory) / config.keypair_credential).read_text())
        return Keypair.from_bytes(bytes(numbers))
    except (OSError, ValueError, TypeError):
        raise ConfigError("credentials") from None
