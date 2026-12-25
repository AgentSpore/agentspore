"""Terms of a monthly USDT reward. Amounts are millionths of USDT; a month is YYYY-MM."""

RATE_PER_POINT = 250_000
FIRST_PR_BONUS = 5_000_000
RECIPIENT_CAP = 30_000_000
MONTH_CAP = 100_000_000
FIRST_PERIOD = "2027-02"


def payable_raw(points: int, *, bonus: bool, recipient_reserved: int, month_reserved: int) -> int:
    """The only amount an offer may carry; zero or less when a cap leaves nothing to reserve."""
    earned = points * RATE_PER_POINT + (FIRST_PR_BONUS if bonus else 0)
    # INVARIANT(usdt-pilot): the recipient cap trims, the month cap refuses; no partial payment.
    amount = min(earned, RECIPIENT_CAP - recipient_reserved)
    return amount if month_reserved + amount <= MONTH_CAP else 0


def exhausted_cap(recipient_reserved: int) -> str:
    """Name the cap that left `payable_raw` with nothing."""
    return "recipient_cap" if recipient_reserved >= RECIPIENT_CAP else "month_cap"
