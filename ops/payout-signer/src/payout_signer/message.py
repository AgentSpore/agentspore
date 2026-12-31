"""Accept one native SOL transfer or one configured TransferChecked.

Token transfers must come from the signer's own associated account.
The token transfer may be preceded by one CreateIdempotent for the recipient's associated account.
"""

from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.message import Message
from solders.pubkey import Pubkey
from solders.system_program import TransferParams, transfer
from solders.token.associated import get_associated_token_address

from payout_signer.config import SOL_ASSET, SOL_MINT, USDT_ASSET, USDT_MINT, Config
from payout_signer.limits import Transfer

TOKEN_2022 = Pubkey.from_string("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
TOKEN_CLASSIC = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
SYSTEM_PROGRAM = Pubkey.default()
ATA_PROGRAM = Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
ASPORE_MINT = Pubkey.from_string("5ZkjEjfDAPuSg7pRxCRJsJuZ8FByRSyAgAA8SLMMpump")
TRANSFER_CHECKED = 12
CREATE_IDEMPOTENT = b"\x01"


class RejectedMessageError(Exception):
    """The message is not the single permitted transfer."""


def validate_message(raw: bytes, signer: Pubkey, config: Config) -> Transfer:
    """Parse natively, then require the bytes to equal the one message we would build ourselves."""
    mint = config.mint
    program = TOKEN_CLASSIC if config.asset == USDT_ASSET else TOKEN_2022
    try:
        message = Message.from_bytes(raw)
        if config.asset == SOL_ASSET:
            return _native_transfer(raw, message, signer)
        keys = message.account_keys
        *creates, instruction = message.instructions
        if len(creates) > 1:
            raise RejectedMessageError
        wallet = _created_wallet(creates[0], keys, signer, mint) if creates else None
        source, mint_key, destination, authority = (keys[i] for i in instruction.accounts)
        amount = int.from_bytes(instruction.data[1:9], "little")
        if wallet is not None:  # the transfer must go to the account this message creates
            destination = get_associated_token_address(wallet, mint, program)
        expected = _expected_message(
            (signer, mint, config.decimals, destination, amount, wallet, program),
            message.recent_blockhash,
        )
        if len(instruction.accounts) != 4 or keys[instruction.program_id_index] != program:
            raise RejectedMessageError
    except (ValueError, TypeError, IndexError):
        raise RejectedMessageError from None
    own_source = get_associated_token_address(signer, mint, program)
    exact = (source, mint_key, authority) == (own_source, mint, signer)
    if not exact or amount < 1 or bytes(expected) != raw:
        raise RejectedMessageError
    return Transfer(recipient=str(destination), amount=amount, creates_ata=wallet is not None)


def _native_transfer(raw: bytes, message: Message, signer: Pubkey) -> Transfer:
    """Bind the byte-for-byte System Program transfer, including payer and account flags."""
    (instruction,) = message.instructions
    source, destination = (message.account_keys[i] for i in instruction.accounts)
    reserved = (
        signer,
        SYSTEM_PROGRAM,
        TOKEN_CLASSIC,
        TOKEN_2022,
        ATA_PROGRAM,
        SOL_MINT,
        USDT_MINT,
        ASPORE_MINT,
    )
    if source != signer or not destination.is_on_curve() or destination in reserved:
        raise RejectedMessageError
    if len(instruction.data) != 12:
        raise RejectedMessageError
    lamports = int.from_bytes(instruction.data[4:], "little")
    params = TransferParams(from_pubkey=signer, to_pubkey=destination, lamports=lamports)
    expected = Message.new_with_blockhash([transfer(params)], signer, message.recent_blockhash)
    if not lamports or bytes(expected) != raw:
        raise RejectedMessageError
    return Transfer(recipient=str(destination), amount=lamports)


def _created_wallet(instruction, keys: list, signer: Pubkey, mint: Pubkey) -> Pubkey:
    """Owner of the account the create instruction makes; the byte comparison pins the rest."""
    if (
        keys[instruction.program_id_index] != ATA_PROGRAM
        or instruction.data != CREATE_IDEMPOTENT
        or len(instruction.accounts) != 6
    ):
        raise RejectedMessageError
    wallet = keys[instruction.accounts[2]]
    reserved = (signer, mint, TOKEN_2022, TOKEN_CLASSIC, ATA_PROGRAM, SYSTEM_PROGRAM)
    if not wallet.is_on_curve() or wallet in reserved:
        raise RejectedMessageError
    return wallet


def _expected_message(fields: tuple, blockhash: Hash) -> Message:
    signer, mint, decimals, destination, amount, wallet, program = fields
    data = bytes([TRANSFER_CHECKED]) + amount.to_bytes(8, "little") + bytes([decimals])
    metas = [
        AccountMeta(get_associated_token_address(signer, mint, program), False, True),
        AccountMeta(mint, False, False),
        AccountMeta(destination, False, True),
        AccountMeta(signer, True, False),
    ]
    instructions = [Instruction(program, data, metas)]
    if wallet is not None:
        instructions.insert(0, _create_instruction(signer, mint, wallet, program))
    return Message.new_with_blockhash(instructions, signer, blockhash)


def _create_instruction(
    signer: Pubkey, mint: Pubkey, wallet: Pubkey, program: Pubkey
) -> Instruction:
    metas = [
        AccountMeta(signer, True, True),
        AccountMeta(get_associated_token_address(wallet, mint, program), False, True),
        AccountMeta(wallet, False, False),
        AccountMeta(mint, False, False),
        AccountMeta(SYSTEM_PROGRAM, False, False),
        AccountMeta(program, False, False),
    ]
    return Instruction(ATA_PROGRAM, CREATE_IDEMPOTENT, metas)
