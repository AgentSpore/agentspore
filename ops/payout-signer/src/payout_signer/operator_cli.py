"""Operator commands behind `python -m payout_signer.approvals`."""

import argparse
import sys
from pathlib import Path

from payout_signer import approvals, term_approvals

TERM_ACTIONS = {"approve-terms": "terms_approved", "revoke-terms": "terms_revoked"}


def main() -> int:
    if not sys.argv[1:] or sys.argv[1] not in TERM_ACTIONS:
        return approvals.main()
    parser = argparse.ArgumentParser(description=term_approvals.__doc__)
    parser.add_argument("action", choices=tuple(TERM_ACTIONS))
    parser.add_argument("directory", type=Path)
    parser.add_argument("subject", help="reservation file to approve, or quote id to revoke")
    args = parser.parse_args()
    try:
        if args.action == "approve-terms":
            term_approvals.approve_terms(args.directory, Path(args.subject))
        else:
            term_approvals.revoke_terms(args.directory, args.subject)
    except (OSError, ValueError, TypeError):
        print("decision_failed")
        return 1
    print(TERM_ACTIONS[args.action])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
