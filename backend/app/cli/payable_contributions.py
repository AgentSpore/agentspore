"""Read-only operator view of payable contributions: one line per row, totals per status/wallet."""

import argparse
import asyncio
import re
import sys
from collections import Counter
from typing import TextIO

from app.core.database import async_session_maker
from app.repositories.payable_contribution_repo import PayableContributionRepository

STATUSES = ("held", "payable", "capped", "rejected")


def period_arg(value: str) -> str:
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise argparse.ArgumentTypeError("expected YYYY-MM")
    return value


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Read-only: no row is changed, no money moves.")
    sub = root.add_subparsers(dest="action", required=True)
    listing = sub.add_parser("list")
    listing.add_argument("--period", type=period_arg, required=True)
    listing.add_argument("--status", choices=STATUSES)
    return root


def render(rows: list[dict]) -> str:
    """One line per row, then the count per status and the points per author wallet."""
    lines = [
        f"{r['id']} PR#{r['pr_number'] or '-'} project={r['project_id']} "
        f"author={r['author_agent_id']} {r['status']} points={r['points']} "
        f"reasons={','.join(r['reasons']) or '-'} merged_at={r['merged_at'].isoformat()} "
        f"hold_until={r['hold_until'].isoformat()}"
        for r in rows
    ]
    counts = Counter(r["status"] for r in rows)
    lines.append("total " + " ".join(f"{s}={counts[s]}" for s in STATUSES))
    points: Counter = Counter()
    for r in rows:
        if r["author_wallet"]:
            points[r["author_wallet"]] += r["points"]
    lines.extend(f"{wallet} points={total}" for wallet, total in sorted(points.items()))
    return "\n".join(lines) + "\n"


async def run(arguments: list[str], destination: TextIO) -> int:
    """Print the period listing; invalid arguments exit through argparse."""
    args = parser().parse_args(arguments)
    async with async_session_maker() as db:
        rows = await PayableContributionRepository(db).list_period(args.period, args.status)
        await db.rollback()
    destination.write(render(rows))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run(sys.argv[1:], sys.stdout)))
