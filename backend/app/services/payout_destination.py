"""Token-2022 destination checks shared by payout producers: ATA derivation and chain verdicts."""

import asyncio
from collections import Counter

import httpx
from solders.pubkey import Pubkey
from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.payout_delivery_repo import PayoutDeliveryRepository
from app.schemas.payout_delivery import (
    SYSTEM_PROGRAM,
    AllocationIntent,
    AllocationKey,
    NetworkConfig,
)
from app.services.payout_delivery_service import NetworkMismatchError, admit_intent, rpc_call

TOKEN_2022 = Pubkey.from_string("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
ASSOCIATED_TOKEN_PROGRAM = Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
OUTCOMES = {"accepted": "linked", "replayed": "replayed", "conflict": "conflict"}
RPC_FAILURES = (httpx.HTTPError, ValueError, KeyError, TypeError)


def associated_token_account(wallet: Pubkey, mint: Pubkey) -> Pubkey:
    """Derive the Token-2022 associated token account address."""
    seeds = [bytes(wallet), bytes(TOKEN_2022), bytes(mint)]
    return Pubkey.find_program_address(seeds, ASSOCIATED_TOKEN_PROGRAM)[0]


def allowed_extensions(info: dict) -> bool:
    """Only extensions that cannot make a plain transferChecked fail."""
    extensions = info.get("extensions", [])
    if not isinstance(extensions, list):
        return False
    for item in extensions:
        name = item.get("extension") if isinstance(item, dict) else None
        if name == "memoTransfer":
            state = item.get("state")
            if (
                not isinstance(state, dict)
                or state.get("requireIncomingTransferMemos") is not False
            ):
                return False
        elif name != "immutableOwner":
            return False
    return True


def usable_token_account(value: dict | None, wallet: str, mint: str) -> bool:
    """Accept only an initialized Token-2022 account of this mint owned by this wallet."""
    data = value.get("data") if value else None
    parsed = data.get("parsed") if isinstance(data, dict) else None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("info"), dict):
        return False
    info = parsed["info"]
    return (
        value is not None
        and value.get("owner") == str(TOKEN_2022)
        and parsed.get("type") == "account"
        and info.get("mint") == mint
        and info.get("owner") == wallet
        and info.get("state") == "initialized"
        and allowed_extensions(info)
    )


def plain_system_account(value: dict | None) -> bool:
    """True for an absent account or a System-owned one with no data."""
    if value is None:
        return True
    return (
        isinstance(value, dict) and value.get("owner") == SYSTEM_PROGRAM and value.get("space") == 0
    )


def ata_creation_verdict(values: list, wallet: str, mint: str) -> str | None:
    """Failure verdict for shape B (create ATA, then transfer), None when admissible."""
    wallet_value, ata_value = values
    if not Pubkey.from_string(wallet).is_on_curve() or not plain_system_account(wallet_value):
        return "invalid_wallet"
    if plain_system_account(ata_value) or usable_token_account(ata_value, wallet, mint):
        return None
    return "bad_token_account"


class ChainChecker:
    """Asks the trusted network whether a recipient can receive a Token-2022 transfer."""

    def __init__(self, config: NetworkConfig, client: httpx.Client) -> None:
        self.config = config
        self.client = client

    def _check_genesis(self) -> None:
        genesis = rpc_call(self.client, str(self.config.rpc_endpoint), "getGenesisHash", [])
        if genesis != self.config.trusted_genesis_hash:
            raise NetworkMismatchError

    async def bind_network(self) -> str | None:
        """Return a failure verdict unless the endpoint serves the trusted network."""
        try:
            await asyncio.to_thread(self._check_genesis)
        except NetworkMismatchError:
            return "configuration_error"
        except RPC_FAILURES:
            return "rpc_error"
        return None

    def _account_usable(self, address: Pubkey, wallet: str, mint: str) -> bool:
        params = [str(address), {"encoding": "jsonParsed", "commitment": "finalized"}]
        result = rpc_call(self.client, str(self.config.rpc_endpoint), "getAccountInfo", params)
        return usable_token_account(result["value"], wallet, mint)

    def _wallet_and_ata(self, wallet: str, address: Pubkey) -> list:
        params = [[wallet, str(address)], {"encoding": "jsonParsed", "commitment": "finalized"}]
        result = rpc_call(self.client, str(self.config.rpc_endpoint), "getMultipleAccounts", params)
        values = result["value"]
        if not isinstance(values, list) or len(values) != 2:
            raise ValueError
        if any(entry is not None and not isinstance(entry, dict) for entry in values):
            raise ValueError
        return values

    async def precheck(self, wallet: str, mint: str) -> tuple[str | None, Pubkey | None]:
        """(refusal, address): derive the recipient's token account and ask the chain about it."""
        try:
            address = associated_token_account(Pubkey.from_string(wallet), Pubkey.from_string(mint))
        except ValueError:
            return "invalid_wallet", None
        refusal = await self.verdict(wallet, mint, address)
        return (refusal, None) if refusal else (None, address)

    async def verdict(self, wallet: str, mint: str, address: Pubkey) -> str | None:
        """Ask the chain; None means the destination is usable."""
        try:
            if self.config.create_recipient_ata:
                values = await asyncio.to_thread(self._wallet_and_ata, wallet, address)
                return ata_creation_verdict(values, wallet, mint)
            usable = await asyncio.to_thread(self._account_usable, address, wallet, mint)
        except RPC_FAILURES:
            return "rpc_error"
        return None if usable else "no_token_account"


def build_intent(
    config: NetworkConfig, key: AllocationKey, token: dict, recipient: str, raw_amount: str
) -> AllocationIntent:
    """Intent paying `raw_amount` of the program token to the recipient's associated account."""
    destination = associated_token_account(
        Pubkey.from_string(recipient), Pubkey.from_string(token["mint"])
    )
    return AllocationIntent(
        **key.model_dump(),
        genesis_hash=config.trusted_genesis_hash,
        mint=token["mint"],
        program=token["token_program"],
        source=config.source_token_account,
        destination=str(destination),
        authority=config.signer_pubkey,
        fee_payer=config.signer_pubkey,
        recipient=recipient,
        decimals=token["decimals"],
        raw_amount=raw_amount,
    )


async def admit_and_commit(
    db: AsyncSession, intent: AllocationIntent, apply: bool
) -> tuple[str, str | None]:
    """Admit the intent; commit only when `apply` and it is not a conflict."""
    result = await admit_intent(PayoutDeliveryRepository(db), intent)
    outcome = OUTCOMES.get(result["verdict"])
    if outcome is None:
        raise RuntimeError("admission failed")
    if apply and outcome != "conflict":
        await db.commit()
    return outcome, result.get("intent_id") if apply else None


def run_summary(counts: Counter[str], apply: bool, intents: list[str]) -> dict:
    """Operator verdict: linked/replayed/conflict totals, other outcomes as skipped."""
    totals = {name: counts.pop(name, 0) for name in ("linked", "replayed", "conflict")}
    return {
        "verdict": "ok",
        "applied": apply,
        **totals,
        "skipped": dict(counts),
        "intents": intents,
    }
