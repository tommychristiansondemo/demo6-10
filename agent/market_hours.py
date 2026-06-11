"""Market hours checking for the trading agent."""

from datetime import datetime
from zoneinfo import ZoneInfo

from agent.constants import MARKET_CLOSE, MARKET_OPEN

# Eastern Time zone
EASTERN = ZoneInfo("America/New_York")


def is_market_open(now: datetime | None = None) -> bool:
    """Check if the market is currently open.

    Market hours are 9:30 AM to 4:00 PM Eastern Time.
    9:30:00 AM ET is considered open (inclusive).
    4:00:00 PM ET is considered closed (exclusive).

    Args:
        now: Optional datetime to check. If None, uses current UTC time
             converted to Eastern. If provided, it will be converted to
             Eastern Time if timezone-aware, or assumed to be Eastern
             if timezone-naive.

    Returns:
        True if the market is open, False otherwise.
    """
    if now is None:
        now = datetime.now(tz=EASTERN)
    elif now.tzinfo is None:
        # Assume naive datetimes are in Eastern Time
        now = now.replace(tzinfo=EASTERN)
    else:
        # Convert timezone-aware datetimes to Eastern
        now = now.astimezone(EASTERN)

    current_time = now.time()
    return MARKET_OPEN <= current_time < MARKET_CLOSE
