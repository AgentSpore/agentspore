"""Native SOL preflight, outside the DB transaction. Amounts and network fees are lamports."""

import base64

import httpx

from app.schemas.payout_delivery import ReceiptIntent, SignedCandidate
from app.services.payout_delivery_service import rpc_result
from app.services.payout_destination import plain_system_account


def _amount(value: object) -> int:
    if type(value) is not int or not 0 <= value < 2**64:
        raise ValueError
    return value


def funded(client: httpx.Client, intent: ReceiptIntent, wire: SignedCandidate) -> bool:
    """Check the fee of the exact signed message, rent and both accounts at a current slot."""
    message = base64.b64encode(wire.message_bytes).decode()
    final = {"commitment": "finalized"}
    result = rpc_result(client, intent, "getFeeForMessage", [message, final])
    fee = _amount(result["value"])
    slot = _amount(result["context"]["slot"])
    rent = _amount(rpc_result(client, intent, "getMinimumBalanceForRentExemption", [0, final]))
    if not slot or not fee or not rent:
        raise ValueError
    accounts = rpc_result(
        client,
        intent,
        "getMultipleAccounts",
        [
            [intent.source, intent.recipient],
            {**final, "minContextSlot": slot, "encoding": "base64"},
        ],
    )
    if _amount(accounts["context"]["slot"]) < slot:
        raise ValueError
    source, recipient = accounts["value"]
    for wallet in (source, recipient):
        if wallet is not None and (
            not plain_system_account(wallet)
            or wallet["executable"] is not False
            or wallet["data"] != ["", "base64"]
        ):
            raise ValueError
    amount = int(intent.raw_amount)
    existing = 0 if recipient is None else _amount(recipient["lamports"])
    return (
        source is not None
        and _amount(source["lamports"]) >= amount + fee + rent
        and rent <= existing + amount < 2**64
    )
