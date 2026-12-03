"""`deny --grant` rejects one pending application on real PostgreSQL."""

import json
from io import StringIO
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from test_marketplace_tasks import marketplace_pg as marketplace_pg
from test_welcome_reward_decisions import review as _review
from test_welcome_rewards import ledger as _ledger

from app.cli import welcome_reward_decisions as cli
from app.services import welcome_reward_decision_service as module

ledger = _ledger
review = _review

pytestmark = pytest.mark.integration

DECISIONS = "SELECT count(*) FROM reward_eligibility_decisions"


@pytest.fixture
def mailer(monkeypatch):
    fake = AsyncMock()
    fake.send_welcome_decision_email.return_value = True
    monkeypatch.setattr(module, "get_email_service", lambda: fake)
    return fake.send_welcome_decision_email


async def deny(maker, grant, apply=False):
    destination = StringIO()
    code = await cli.run_deny(destination, grant, apply, session_factory=maker)
    return code, json.loads(destination.getvalue())


async def scalar(maker, sql, **params):
    async with maker.begin() as db:
        return await db.scalar(text(sql), params)


async def grant_of(maker, owner):
    return str(
        await scalar(maker, "SELECT id FROM welcome_reward_grants WHERE owner_user_id=:o", o=owner)
    )


async def test_dry_run_writes_nothing(review, mailer):
    ledger, _ = review
    code, out = await deny(ledger.maker, (await grant_of(ledger.maker, ledger.other))[:8])
    assert (code, out) == (0, {"verdict": "validated", "applied": False})
    assert await scalar(ledger.maker, DECISIONS) == 0
    mailer.assert_not_called()


async def test_apply_denies_one_by_prefix_and_review_drops_it(review, mailer):
    ledger, _ = review
    grant = await grant_of(ledger.maker, ledger.other)
    code, out = await deny(ledger.maker, grant[:8], apply=True)
    assert code == 0 and out["verdict"] == "recorded" and out["applied"] is True
    assert out["revision"] == 1
    row = await scalar(
        ledger.maker,
        "SELECT outcome||':'||coalesce(beneficiary_key,'-') FROM reward_eligibility_decisions",
    )
    assert row == "deny:-"
    destination = StringIO()
    await cli.run_review(destination, session_factory=ledger.maker)
    assert destination.getvalue().rstrip().endswith("pending=1 shown=1 clean=0")
    assert grant[:8] not in destination.getvalue()


async def test_full_uuid_works_and_decided_grant_is_not_found(review, mailer):
    ledger, _ = review
    grant = await grant_of(ledger.maker, ledger.other)
    assert (await deny(ledger.maker, grant, apply=True))[1]["verdict"] == "recorded"
    code, out = await deny(ledger.maker, grant, apply=True)
    assert (code, out) == (6, {"verdict": "not_found", "applied": False})
    assert await scalar(ledger.maker, DECISIONS) == 1


async def test_unknown_prefix_not_found(review, mailer):
    ledger, _ = review
    code, out = await deny(ledger.maker, "ffffffff", apply=True)
    assert (code, out) == (6, {"verdict": "not_found", "applied": False})
    assert await scalar(ledger.maker, DECISIONS) == 0


async def test_prefix_matching_two_applications_writes_nothing(review, mailer):
    ledger, _ = review
    code, out = await deny(ledger.maker, "", apply=True)  # empty prefix matches both grants
    assert (code, out) == (14, {"verdict": "ambiguous", "applied": False})
    assert await scalar(ledger.maker, DECISIONS) == 0


@pytest.mark.parametrize("verified,sent", [(True, 1), (False, 0)])
async def test_email_only_to_verified_address_after_commit(review, mailer, verified, sent):
    ledger, _ = review
    async with ledger.maker.begin() as db:
        await db.execute(
            text(
                "UPDATE users SET is_verified=:v, email_proof_at=NULL, email_proof_email=NULL,"
                " email_proof_source=NULL WHERE id=:o"
            ),
            {"v": verified, "o": ledger.owner},
        )
    grant = await grant_of(ledger.maker, ledger.owner)
    committed_at_send = []

    async def probe(*_):
        committed_at_send.append(await scalar(ledger.maker, DECISIONS))
        return True

    mailer.side_effect = probe
    assert (await deny(ledger.maker, grant[:8], apply=True))[1]["verdict"] == "recorded"
    assert mailer.call_count == sent
    assert committed_at_send == [1] * sent  # separate session sees the decision at send time
    if sent:
        assert mailer.call_args.args[1] is False


@pytest.mark.parametrize(
    "args",
    [[], ["--grant"], ["--grant", "zz"], ["--grant", "abc"], ["--grant", "d5f009a6", "x"],
     ["--grant", "d5f009a6", "--apply", "--apply"], ["--grant", "d5f009a6%"]],
)  # fmt: skip
def test_bad_arguments_invalid_input_without_echo(args):
    destination = StringIO()
    assert cli.main_deny(args, destination) == 5
    assert json.loads(destination.getvalue()) == {"verdict": "invalid_input"}


def test_main_routes_deny():
    destination = StringIO()
    assert cli.main(["deny", "--grant"], StringIO(), destination) == 5


async def test_expired_allow_is_superseded_by_deny_with_one_email(review, mailer):
    ledger, allow = review
    assert (await cli.execute(allow, True, ledger.maker))["verdict"] == "recorded"
    async with ledger.maker.begin() as db:
        await db.execute(text("ALTER TABLE reward_eligibility_decisions DISABLE TRIGGER USER"))
        await db.execute(
            text("UPDATE reward_eligibility_decisions SET issued_at=issued_at - interval '2 days',"
                 " expires_at=expires_at - interval '2 days'")
        )  # fmt: skip
        await db.execute(text("ALTER TABLE reward_eligibility_decisions ENABLE TRIGGER USER"))
    mailer.reset_mock()
    grant = await grant_of(ledger.maker, ledger.owner)
    code, out = await deny(ledger.maker, grant[:8], apply=True)
    assert (code, out["verdict"], out.get("revision")) == (0, "recorded", 2)
    assert mailer.call_count == 1 and mailer.call_args.args[1] is False
