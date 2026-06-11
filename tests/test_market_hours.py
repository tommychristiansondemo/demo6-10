"""Unit tests for market hours module."""

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from agent.market_hours import EASTERN, is_market_open


class TestIsMarketOpen:
    """Tests for is_market_open function."""

    def test_market_open_at_930(self):
        """9:30:00 AM ET is open (inclusive boundary)."""
        dt = datetime(2024, 1, 15, 9, 30, 0, tzinfo=EASTERN)
        assert is_market_open(dt) is True

    def test_market_closed_at_1600(self):
        """4:00:00 PM ET is closed (exclusive boundary)."""
        dt = datetime(2024, 1, 15, 16, 0, 0, tzinfo=EASTERN)
        assert is_market_open(dt) is False

    def test_market_closed_before_930(self):
        """9:29:59 AM ET is closed."""
        dt = datetime(2024, 1, 15, 9, 29, 59, tzinfo=EASTERN)
        assert is_market_open(dt) is False

    def test_market_open_after_930(self):
        """9:30:01 AM ET is open."""
        dt = datetime(2024, 1, 15, 9, 30, 1, tzinfo=EASTERN)
        assert is_market_open(dt) is True

    def test_market_open_midday(self):
        """12:00 PM ET is open."""
        dt = datetime(2024, 1, 15, 12, 0, 0, tzinfo=EASTERN)
        assert is_market_open(dt) is True

    def test_market_closed_after_1600(self):
        """4:00:01 PM ET is closed."""
        dt = datetime(2024, 1, 15, 16, 0, 1, tzinfo=EASTERN)
        assert is_market_open(dt) is False

    def test_market_open_just_before_close(self):
        """3:59:59 PM ET is open."""
        dt = datetime(2024, 1, 15, 15, 59, 59, tzinfo=EASTERN)
        assert is_market_open(dt) is True

    def test_market_closed_early_morning(self):
        """6:00 AM ET is closed."""
        dt = datetime(2024, 1, 15, 6, 0, 0, tzinfo=EASTERN)
        assert is_market_open(dt) is False

    def test_market_closed_evening(self):
        """8:00 PM ET is closed."""
        dt = datetime(2024, 1, 15, 20, 0, 0, tzinfo=EASTERN)
        assert is_market_open(dt) is False

    def test_utc_conversion(self):
        """UTC time is correctly converted to Eastern."""
        # 2:30 PM UTC = 9:30 AM ET (during EST, UTC-5)
        dt_utc = datetime(2024, 1, 15, 14, 30, 0, tzinfo=timezone.utc)
        assert is_market_open(dt_utc) is True

    def test_utc_before_market(self):
        """UTC time before market open converts correctly."""
        # 2:29 PM UTC = 9:29 AM ET (during EST, UTC-5)
        dt_utc = datetime(2024, 1, 15, 14, 29, 0, tzinfo=timezone.utc)
        assert is_market_open(dt_utc) is False

    def test_naive_datetime_assumed_eastern(self):
        """Naive datetime is assumed to be Eastern."""
        dt = datetime(2024, 1, 15, 10, 0, 0)
        assert is_market_open(dt) is True

    def test_none_uses_current_time(self):
        """When now is None, uses current time (smoke test)."""
        # Just verify it doesn't raise
        result = is_market_open(None)
        assert isinstance(result, bool)

    def test_microsecond_precision_open_boundary(self):
        """9:30:00.000000 AM ET is open."""
        dt = datetime(2024, 1, 15, 9, 30, 0, 0, tzinfo=EASTERN)
        assert is_market_open(dt) is True

    def test_microsecond_precision_close_boundary(self):
        """4:00:00.000000 PM ET is closed."""
        dt = datetime(2024, 1, 15, 16, 0, 0, 0, tzinfo=EASTERN)
        assert is_market_open(dt) is False
