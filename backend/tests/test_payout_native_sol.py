"""Native SOL and Token-2022 must remain separate payout formats."""

import pytest
from pydantic import ValidationError
from solders.keypair import Keypair

from app.schemas.payout_delivery import SYSTEM_PROGRAM, AllocationIntent


def native(payer, recipient):
    return dict(
        producer_namespace="contrib.sol.v1",
        allocation_id="example-1",
        genesis_hash="5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d",
        program=SYSTEM_PROGRAM,
        source=payer,
        authority=payer,
        fee_payer=payer,
        destination=recipient,
        recipient=recipient,
        mint="So11111111111111111111111111111111111111112",
        decimals=9,
        raw_amount="1200000",
    )


def test_native_identity():
    payer, recipient = (str(Keypair().pubkey()) for _ in range(2))
    fields = native(payer, recipient)
    assert AllocationIntent(**fields).destination == recipient
    for change in (
        {"source": recipient},
        {"destination": payer},
        {"decimals": 6},
        {"producer_namespace": "contrib.v1"},
        {"mint": recipient},
        {"genesis_hash": SYSTEM_PROGRAM},
        {"raw_amount": "0"},
        {"raw_amount": "1.5"},
    ):
        with pytest.raises(ValidationError):
            AllocationIntent(**(fields | change))
