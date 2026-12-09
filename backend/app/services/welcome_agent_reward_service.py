"""Welcome reward for agents without an owner: apply, read, advance and operator decisions."""

from datetime import timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories.welcome_agent_reward_repo import WelcomeAgentRewardRepository
from app.repositories.welcome_reward_repo import WelcomeRewardRepository
from app.schemas.welcome_agent_rewards import WelcomeAgentReviewRow, WelcomeAgentView
from app.schemas.welcome_reward_decisions import WelcomeRewardDecisionResult

AUTHORITY_REF = "operator:agent-v1"
DELETED_AUTHORITY_REF = "system:agent-deleted-v1"
# The grant states a denial may reach; an `available` grant is approved money and is never denied.
DENIABLE_STATES = ("application", "frozen")
# Wallet pause (72 h) plus room for the manual link step; user decisions live 1 day.
DECISION_TTL = timedelta(days=7)
SCAN_LIMIT = 200


class WelcomeAgentRewardService:
    def __init__(self, repo: WelcomeAgentRewardRepository, ledger: WelcomeRewardRepository) -> None:
        self.repo = repo
        self.ledger = ledger

    @staticmethod
    def _refusal(agent: dict | None, program: dict) -> str | None:
        """Why the agent cannot apply (a stable reason code), or None when it can."""
        if agent is None:
            return "not_eligible"
        start, end = program.get("admission_start"), program.get("admission_end")
        created = agent["created_at"]
        checks = (
            (agent["rewards_excluded"], "rewards_excluded"),
            (agent["owner_user_id"] is not None, "owner_path"),
            (not agent["solana_wallet"], "wallet_required"),
            (not program.get("enabled"), "program_disabled"),
            (start is None or created < start or bool(end and created >= end), "outside_window"),
        )
        return next((code for failed, code in checks if failed), None)

    @classmethod
    def _eligible(cls, agent: dict | None, program: dict) -> bool:
        return cls._refusal(agent, program) is None

    @staticmethod
    def _admitted(decision: dict | None, agent: dict, program: dict) -> bool:
        """A current allow for the agent's present wallet under today's tariff."""
        return bool(
            decision
            and decision["current"]
            and decision["outcome"] == "allow"
            and decision["beneficiary_key"] == f"solana:{agent['solana_wallet']}"
            and decision["policy_version"] == program["tariff_version"]
        )

    async def read(self, agent_id: UUID) -> WelcomeAgentView:
        """Card state; never writes."""
        agent, program, grant = await self.repo.context(agent_id)
        return await self._view(agent, program, grant)

    async def _view(
        self, agent: dict | None, program: dict, grant: dict | None
    ) -> WelcomeAgentView:
        amount = grant["amount_raw"] if grant else None
        if grant is None:
            refusal = await self._new_refusal(agent, program)
            return WelcomeAgentView(
                state="not_eligible" if refusal else "not_applied",
                reason=refusal or "not_applied",
            )
        if not program["enabled"] or grant["state"] in {"denied", "frozen", "available"}:
            reason = "program_disabled" if not program["enabled"] else grant["state"]
            return WelcomeAgentView(state=grant["state"], reason=reason, amount_raw=amount)
        decision = await self.repo.decision(grant["id"])
        if agent is None or not self._admitted(decision, agent, program):
            return WelcomeAgentView(state="application", reason="risk_review")
        if await self.ledger.free_funding() < program["amount_raw"]:
            return WelcomeAgentView(state="application", reason="funding_unavailable")
        return WelcomeAgentView(state="application", reason="awaiting_link")

    async def _new_refusal(self, agent: dict | None, program: dict) -> str | None:
        """Why an agent without a grant cannot apply, including a wallet that is already taken."""
        refusal = self._refusal(agent, program)
        if agent and refusal is None and await self.repo.wallet_taken(agent["solana_wallet"], None):
            return "wallet_already_rewarded"
        return refusal

    async def apply(self, agent_id: UUID) -> WelcomeAgentView:
        """Record at most one eligible application with a wallet snapshot, never a promise."""
        agent, program, grant = await self.repo.context(agent_id, lock=True)
        if grant is None and await self._new_refusal(agent, program) is None:
            assert agent is not None
            await self.repo.apply(agent_id, agent["solana_wallet"])
            grant = (await self.repo.context(agent_id))[2]
        return await self._view(agent, program, grant)

    async def advance(self, agent_id: UUID) -> WelcomeAgentView:
        """Link-time step: freeze an admitted application, or unlock after the wallet pause."""
        agent, program, grant = await self.repo.context(agent_id, lock=True)
        if grant and self._eligible(agent, program):
            assert agent is not None
            if grant["state"] == "application":
                await self._freeze(agent, program, grant)
            elif grant["state"] == "frozen":
                await self.repo.available(grant["id"])
            grant = (await self.repo.context(agent_id))[2]
        return await self._view(agent, program, grant)

    async def link_refusal(self, agent_id: UUID) -> str | None:
        """Advance toward `available`; None when it is, else why not.

        Only a wallet equal to the frozen snapshot counts, and `decision_lapsed` marks a frozen
        grant whose allow expired: an operator must approve it again.
        """
        view = await self.advance(agent_id)
        if view.state == "frozen":
            view = await self.advance(agent_id)
        facts = await self.repo.payout_facts(agent_id)
        if facts is None or facts["wallet"] != facts["snapshot"]:
            return "not_available"
        if view.state == "available" and view.reason == "available":
            return None
        if view.state == "frozen" and not await self.repo.admitted(facts["grant_id"]):
            return "decision_lapsed"
        return "not_available"

    async def _freeze(self, agent: dict, program: dict, grant: dict) -> None:
        decision = await self.repo.decision(grant["id"])
        if (
            self._admitted(decision, agent, program)
            and not await self.repo.wallet_taken(agent["solana_wallet"], grant["id"])
            and await self.ledger.free_funding() >= program["amount_raw"]
        ):
            assert decision is not None
            await self.repo.freeze(grant, program, decision, agent["solana_wallet"])

    async def review_rows(self, limit: int = SCAN_LIMIT) -> list[WelcomeAgentReviewRow]:
        """Open grants (waiting, approved, frozen), oldest first; read-only."""
        return [WelcomeAgentReviewRow(**row) for row in await self.repo.pending(limit, None, True)]

    async def decide(
        self, prefix: str, outcome: Literal["allow", "deny"]
    ) -> WelcomeRewardDecisionResult:
        """Record the operator's decision for the one grant starting with `prefix`.

        An allow needs a waiting grant (a frozen one whose admission lapsed counts) and does not
        freeze (the wallet may change); a deny also reaches an approved or frozen grant and
        releases its funds.
        """
        allow = outcome == "allow"
        await self.repo.begin_mutation()
        found = await self.repo.pending(2, prefix, not allow)
        if len(found) != 1:
            return WelcomeRewardDecisionResult(verdict="ambiguous" if found else "not_found")
        agent, program, grant = await self.repo.context(found[0]["agent_id"], lock=True)
        latest = await self.repo.decision(found[0]["grant_id"])
        open_states = ("application", "frozen")
        if grant is None or grant["state"] not in open_states or agent is None:
            return WelcomeRewardDecisionResult(verdict="not_found")
        if (latest["revision"] if latest else 0) != found[0]["revision"]:
            return WelcomeRewardDecisionResult(verdict="stale")
        if allow and (
            not self._eligible(agent, program)
            or (grant["state"] == "frozen" and agent["solana_wallet"] != grant["wallet"])
            or await self.repo.wallet_taken(agent["solana_wallet"], grant["id"])
        ):
            return WelcomeRewardDecisionResult(verdict="ineligible")
        row = await self.repo.insert_decision(
            {
                "grant_id": grant["id"],
                "agent_id": agent["id"],
                "policy_version": grant["tariff_version"] or program["tariff_version"],
                "outcome": outcome,
                "beneficiary_key": f"solana:{agent['solana_wallet']}" if allow else None,
                "authority_ref": AUTHORITY_REF,
                "evidence_ref": f"{AUTHORITY_REF}:{grant['id']}:r{found[0]['revision']}",
                "ttl": DECISION_TTL,
            }
        )
        if not allow:
            await self.repo.deny(grant["id"])
        return WelcomeRewardDecisionResult.receipt("recorded", row)

    async def deny_for_deleted_agent(self, agent_id: UUID) -> None:
        """Deny the agent's waiting, approved or frozen grant and free its funds.

        The caller holds the agent row lock and has refused an `available` grant already.
        """
        await self.repo.begin_mutation()
        _, program, grant = await self.repo.context(agent_id, lock=True)
        if grant is None or grant["state"] not in DENIABLE_STATES:
            return
        latest = await self.repo.decision(grant["id"])
        if latest is None or latest["outcome"] != "deny":
            revision = latest["revision"] if latest else 0
            await self.repo.insert_decision(
                {
                    "grant_id": grant["id"],
                    "agent_id": agent_id,
                    "policy_version": grant["tariff_version"] or program["tariff_version"],
                    "outcome": "deny",
                    "beneficiary_key": None,
                    "authority_ref": DELETED_AUTHORITY_REF,
                    "evidence_ref": f"{DELETED_AUTHORITY_REF}:{grant['id']}:r{revision}",
                    "ttl": DECISION_TTL,
                }
            )
        await self.repo.deny(grant["id"])


def get_welcome_agent_reward_service(db: AsyncSession) -> WelcomeAgentRewardService:
    """Bind the agent welcome policy to the request transaction."""
    return WelcomeAgentRewardService(WelcomeAgentRewardRepository(db), WelcomeRewardRepository(db))
