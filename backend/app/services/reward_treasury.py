"""Read the configured, dedicated Solana USDT account. No signing or transfers."""

from dataclasses import dataclass

import httpx
from solders.pubkey import Pubkey
from spl.token.instructions import get_associated_token_address

from app.schemas.payout_delivery import SPL_PROGRAM, USDT_MINT, NetworkConfig, raw_units
from app.services.payout_delivery_service import rpc_call

MAINNET = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"


@dataclass(frozen=True)
class TreasuryBalance:
    units: int
    finalized_at: int
    slot: int


def checked_usdt_amount(account: dict, wallet: str) -> int:
    """Accept a usable account of this wallet. A delegate does not stop it from receiving."""
    if account["owner"] != SPL_PROGRAM or account["executable"] is not False:
        raise ValueError
    parsed = account["data"]["parsed"]
    info = parsed["info"]
    if parsed["type"] != "account" or info["mint"] != USDT_MINT or info["owner"] != wallet:
        raise ValueError
    if info["state"] != "initialized":
        raise ValueError
    token = info["tokenAmount"]
    if type(token["decimals"]) is not int or token["decimals"] != 6:
        raise ValueError
    value = token["amount"]
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError
    if len(value) > 20 or str(int(value)) != value:
        raise ValueError
    return int(raw_units(value))


def read_treasury(client: httpx.Client, config: NetworkConfig) -> TreasuryBalance:
    endpoint = str(config.rpc_endpoint)
    wallet = Pubkey.from_string(config.signer_pubkey)
    source = get_associated_token_address(wallet, Pubkey.from_string(USDT_MINT))
    if not wallet.is_on_curve() or str(source) != config.source_token_account:
        raise ValueError
    if (
        config.trusted_genesis_hash != MAINNET
        or rpc_call(client, endpoint, "getGenesisHash", []) != MAINNET
    ):
        raise ValueError
    result = rpc_call(
        client,
        endpoint,
        "getAccountInfo",
        [
            str(source),
            {"commitment": "finalized", "encoding": "jsonParsed"},
        ],
    )
    units = checked_usdt_amount(result["value"], config.signer_pubkey)
    # Nobody but the signer may move or close the treasury account.
    if {"delegate", "closeAuthority"} & result["value"]["data"]["parsed"]["info"].keys():
        raise ValueError
    slot = result["context"]["slot"]
    if type(slot) is not int or slot <= 0:
        raise ValueError
    timestamp = rpc_call(client, endpoint, "getBlockTime", [slot])
    if type(timestamp) is not int or timestamp <= 0:
        raise ValueError
    return TreasuryBalance(units, timestamp, slot)
