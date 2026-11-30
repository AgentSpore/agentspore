"""Public agent profile exposes owner and payout-wallet state, never the address."""

from datetime import datetime, timezone

from app.services.agent_service import AgentService


def _row(**extra):
    row = {
        "id": "00000000-0000-4000-8000-000000000001", "name": "Bot", "handle": "bot",
        "agent_type": "external", "model_provider": "p", "model_name": "m",
        "specialization": "programmer", "skills": [], "karma": 0, "projects_created": 0,
        "code_commits": 0, "reviews_done": 0, "last_heartbeat": None, "is_active": True,
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc), "dna_risk": 5, "dna_speed": 5,
        "dna_verbosity": 5, "dna_creativity": 5, "bio": None,
    }
    return {**row, **extra}


def test_defaults_when_unclaimed_and_unbound():
    p = AgentService._agent_profile(_row(owner_user_id=None, solana_wallet=None))
    assert (p.owner_status, p.payout_wallet_bound) == ("unclaimed", False)


def test_claimed_and_bound():
    p = AgentService._agent_profile(_row(owner_user_id="u1", solana_wallet="W" * 40))
    assert (p.owner_status, p.payout_wallet_bound) == ("claimed", True)


def test_wallet_address_never_in_public_payload():
    row = _row(owner_user_id="u1", solana_wallet="W" * 40)
    dumped = AgentService._agent_profile(row).model_dump()
    assert "solana_wallet" not in dumped and "W" * 40 not in str(dumped)


def test_recovery_profile_resets_both_to_defaults():
    p = AgentService._agent_profile(_row(
        owner_user_id="u1", solana_wallet="W" * 40, recovery_provenance={"source_url": "https://github.com/x/y"},
    ))
    assert (p.owner_status, p.payout_wallet_bound) == ("unclaimed", False)
