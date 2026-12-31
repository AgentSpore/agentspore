"""Proof for one signed native SOL transfer in a finalized legacy receipt."""

import struct

import base58
from solders.hash import Hash, ParseHashError
from solders.instruction import CompiledInstruction
from solders.message import Message
from solders.pubkey import Pubkey
from solders.signature import Signature

from app.schemas.payout_delivery import SYSTEM_PROGRAM, ReceiptIntent

_HEADER = {
    "numRequiredSignatures": 1,
    "numReadonlySignedAccounts": 0,
    "numReadonlyUnsignedAccounts": 1,
}
_EMPTY_ADDRESSES = {"writable": [], "readonly": []}


def _exact_transfer(message: dict, intent: ReceiptIntent) -> bool:
    """Bind the blockhash and exact System transfer to the expected payer signature."""
    keys = [intent.source, intent.destination, SYSTEM_PROGRAM]
    instructions = message["instructions"]
    if (
        message["accountKeys"] != keys
        or message["header"] != _HEADER
        or any(type(v) is not int for v in message["header"].values())
        or message.get("addressTableLookups", []) != []
        or len(instructions) != 1
    ):
        return False
    ix = instructions[0]
    data = struct.pack("<IQ", 2, int(intent.raw_amount))
    if (
        type(ix["programIdIndex"]) is not int
        or ix["programIdIndex"] != 2
        or ix["accounts"] != [0, 1]
        or any(type(i) is not int for i in ix["accounts"])
        or ix["data"] != base58.b58encode(data).decode()
    ):
        return False
    try:
        blockhash = Hash.from_string(message["recentBlockhash"])
    except ParseHashError:
        return False
    accounts = [Pubkey.from_string(key) for key in keys]
    signed = Message.new_with_compiled_instructions(
        1,
        0,
        1,
        accounts,
        blockhash,
        [CompiledInstruction(2, data, bytes([0, 1]))],
    )
    return Signature.from_string(intent.signature).verify(accounts[0], bytes(signed))


def sol_receipt_matches(receipt: dict, intent: ReceiptIntent) -> bool:
    """Only payer and recipient change balances. The network fee is paid on top."""
    meta, transaction = receipt["meta"], receipt["transaction"]
    pre, post, fee, slot = meta["preBalances"], meta["postBalances"], meta["fee"], receipt["slot"]
    if (
        receipt["version"] != "legacy"
        or transaction["signatures"] != [intent.signature]
        or not isinstance(pre, list)
        or not isinstance(post, list)
        or len(pre) != 3
        or len(post) != 3
        or any(type(v) is not int or not 0 <= v < 2**64 for v in (*pre, *post, fee, slot))
        or not fee
        or not slot
        or meta["innerInstructions"] != []
        or meta.get("loadedAddresses", _EMPTY_ADDRESSES) != _EMPTY_ADDRESSES
        or meta.get("preTokenBalances", []) != []
        or meta.get("postTokenBalances", []) != []
    ):
        return False
    amount = int(intent.raw_amount)
    expected = [pre[0] - amount - fee, pre[1] + amount, pre[2]]
    return post == expected and _exact_transfer(transaction["message"], intent)
