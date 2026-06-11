"""Property-based tests for market hours gating (Property 3).

**Validates: Requirements 6.2, 6.3**

Property 3: Market hours gating
For any timestamp outside 9:30 AM – 4:00 PM Eastern Time, is_market_open
shall return False. For any timestamp within that window, it shall return True.
"""

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from hypothesis import given, settings, assume
from hypothesis.strategies import (
    datetimes,
    integers,
    times,
    sampled_from,
    composite,
)

from agent.market_hours import EASTERN, is_market_open

MARKET_OPEN = time(9, 30)
MARKET_CLOSE = time(16, 0)


# --- Strategies ---

@composite
def eastern_naive_datetimes(draw):
    """Generate naive datetimes (assumed Eastern) across all hours."""
    dt = draw(datetimes(
        min_value=datetime(2020, 1, 1),
        max_value=datetime(2030, 12, 31),
    ))
    # Return naive datetime (no tzinfo) — will be treated as Eastern
    return dt.replace(tzinfo=None)


@composite
def eastern_aware_datetimes(draw):
    """Generate timezone-aware datetimes in Eastern Time across all hours."""
    dt = draw(datetimes(
        min_value=datetime(2020, 1, 1),
        max_value=datetime(2030, 12, 31),
    ))
    return dt.replace(tzinfo=EASTERN)


@composite
def utc_aware_datetimes(draw):
    """Generate timezone-aware datetimes in UTC across all hours."""
    dt = draw(datetimes(
        min_value=datetime(2020, 1, 1),
        max_value=datetime(2030, 12, 31),
    ))
    return dt.replace(tzinfo=timezone.utc)


# --- Property Tests ---

class TestMarketHoursGatingProperty:
    """Property 3: Market hours gating.

    **Validates: Requirements 6.2, 6.3**
    """

    @settings(max_examples=200)
    @given(dt=eastern_naive_datetimes())
    def test_naive_datetime_during_market_hours_returns_true(self, dt: datetime):
        """Any naive datetime with time in [9:30, 16:00) ET returns True."""
        t = dt.time()
        assume(MARKET_OPEN <= t < MARKET_CLOSE)

        assert is_market_open(dt) is True

    @settings(max_examples=200)
    @given(dt=eastern_naive_datetimes())
    def test_naive_datetime_outside_market_hours_returns_false(self, dt: datetime):
        """Any naive datetime with time outside [9:30, 16:00) ET returns False."""
        t = dt.time()
        assume(t < MARKET_OPEN or t >= MARKET_CLOSE)

        assert is_market_open(dt) is False

    @settings(max_examples=200)
    @given(dt=eastern_aware_datetimes())
    def test_aware_eastern_during_market_hours_returns_true(self, dt: datetime):
        """Any Eastern-aware datetime with time in [9:30, 16:00) ET returns True."""
        t = dt.time()
        assume(MARKET_OPEN <= t < MARKET_CLOSE)

        assert is_market_open(dt) is True

    @settings(max_examples=200)
    @given(dt=eastern_aware_datetimes())
    def test_aware_eastern_outside_market_hours_returns_false(self, dt: datetime):
        """Any Eastern-aware datetime with time outside [9:30, 16:00) ET returns False."""
        t = dt.time()
        assume(t < MARKET_OPEN or t >= MARKET_CLOSE)

        assert is_market_open(dt) is False

    @settings(max_examples=200)
    @given(dt=utc_aware_datetimes())
    def test_utc_datetime_correctly_converted_to_eastern(self, dt: datetime):
        """Any UTC datetime is correctly converted to Eastern before checking.

        The result must agree with manually converting to Eastern and checking
        whether the Eastern time falls within market hours.
        """
        eastern_dt = dt.astimezone(EASTERN)
        eastern_time = eastern_dt.time()
        expected = MARKET_OPEN <= eastern_time < MARKET_CLOSE

        assert is_market_open(dt) is expected

    @settings(max_examples=100)
    @given(
        hour=integers(min_value=0, max_value=8),
        minute=integers(min_value=0, max_value=59),
        second=integers(min_value=0, max_value=59),
    )
    def test_before_930_always_closed(self, hour: int, minute: int, second: int):
        """Any time before 9:30 AM ET is always closed."""
        # Hours 0-8 are always before 9:30
        dt = datetime(2024, 6, 15, hour, minute, second, tzinfo=EASTERN)
        assert is_market_open(dt) is False

    @settings(max_examples=100)
    @given(
        hour=integers(min_value=16, max_value=23),
        minute=integers(min_value=0, max_value=59),
        second=integers(min_value=0, max_value=59),
    )
    def test_at_or_after_1600_always_closed(self, hour: int, minute: int, second: int):
        """Any time at or after 4:00 PM ET is always closed."""
        dt = datetime(2024, 6, 15, hour, minute, second, tzinfo=EASTERN)
        assert is_market_open(dt) is False

    @settings(max_examples=100)
    @given(
        hour=integers(min_value=10, max_value=15),
        minute=integers(min_value=0, max_value=59),
        second=integers(min_value=0, max_value=59),
    )
    def test_between_10_and_1559_always_open(self, hour: int, minute: int, second: int):
        """Any time between 10:00 AM and 3:59:59 PM ET is always open."""
        dt = datetime(2024, 6, 15, hour, minute, second, tzinfo=EASTERN)
        assert is_market_open(dt) is True

    @settings(max_examples=100)
    @given(
        minute=integers(min_value=30, max_value=59),
        second=integers(min_value=0, max_value=59),
    )
    def test_930_to_959_always_open(self, minute: int, second: int):
        """Any time from 9:30 to 9:59 ET is always open."""
        dt = datetime(2024, 6, 15, 9, minute, second, tzinfo=EASTERN)
        assert is_market_open(dt) is True

    @settings(max_examples=100)
    @given(
        minute=integers(min_value=0, max_value=29),
        second=integers(min_value=0, max_value=59),
    )
    def test_900_to_929_always_closed(self, minute: int, second: int):
        """Any time from 9:00 to 9:29:59 ET is closed (boundary region)."""
        # Exclude exactly 9:30:00 which would be open
        assume(not (minute == 29 and second == 59))  # 9:29:59 is still closed, fine
        dt = datetime(2024, 6, 15, 9, minute, second, tzinfo=EASTERN)
        assert is_market_open(dt) is False
