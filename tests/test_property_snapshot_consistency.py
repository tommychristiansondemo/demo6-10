"""Property-based tests for market snapshot consistency (Property 5).

**Validates: Requirements 7.5, 7.3**

Property 5: Market snapshot consistency
For any single reasoning cycle, all market_snapshots records written shall share
the same timestamp value, and the timestamp shall be a valid ISO 8601 string with
millisecond precision.
"""

import re
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch, call

from hypothesis import given, settings, assume
from hypothesis.strategies import (
    composite,
    floats,
    integers,
    lists,
    sampled_from,
    text,
)

from agent.persistence import write_market_snapshots


# ISO 8601 with millisecond precision pattern: YYYY-MM-DDTHH:MM:SS.mmmZ
ISO_8601_MS_PATTERN = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$"
)

ALPHA_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


# --- Strategies ---


@composite
def valid_ticker_symbols(draw):
    """Generate valid uppercase ticker symbols (1-10 alpha chars)."""
    length = draw(integers(min_value=1, max_value=10))
    ticker = draw(text(alphabet=ALPHA_UPPER, min_size=length, max_size=length))
    return ticker


@composite
def valid_prices(draw):
    """Generate valid positive price values."""
    return draw(floats(min_value=0.01, max_value=99999.99, allow_nan=False, allow_infinity=False))


@composite
def equity_snapshot(draw):
    """Generate a random equity snapshot dict."""
    symbol = draw(valid_ticker_symbols())
    bid = draw(valid_prices())
    ask = draw(valid_prices())
    last = draw(valid_prices())
    return {
        "symbol": symbol,
        "bid": bid,
        "ask": ask,
        "last": last,
        "record_type": "equity",
    }


@composite
def option_snapshot(draw):
    """Generate a random option snapshot dict."""
    symbol = draw(valid_ticker_symbols())
    # Option symbols have more complex names in reality, but for the test
    # we just need a string identifier
    contract_suffix = draw(text(alphabet="0123456789CP", min_size=5, max_size=15))
    option_symbol = f"{symbol}_{contract_suffix}"
    bid = draw(valid_prices())
    ask = draw(valid_prices())
    return {
        "symbol": option_symbol,
        "bid": bid,
        "ask": ask,
        "last": None,
        "record_type": "option",
    }


@composite
def snapshot_batch(draw):
    """Generate a random batch of equity and option snapshots (1-25 items)."""
    equities = draw(lists(equity_snapshot(), min_size=0, max_size=15))
    options = draw(lists(option_snapshot(), min_size=0, max_size=15))
    batch = equities + options
    assume(len(batch) >= 1)
    return batch


@composite
def valid_iso8601_ms_timestamps(draw):
    """Generate valid ISO 8601 timestamps with millisecond precision.

    Format: YYYY-MM-DDTHH:MM:SS.mmmZ
    """
    year = draw(integers(min_value=2020, max_value=2030))
    month = draw(integers(min_value=1, max_value=12))
    day = draw(integers(min_value=1, max_value=28))  # Safe for all months
    hour = draw(integers(min_value=0, max_value=23))
    minute = draw(integers(min_value=0, max_value=59))
    second = draw(integers(min_value=0, max_value=59))
    millisecond = draw(integers(min_value=0, max_value=999))
    return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}.{millisecond:03d}Z"


# --- Property Tests ---


class TestMarketSnapshotConsistencyProperty:
    """Property 5: Market snapshot consistency.

    **Validates: Requirements 7.5, 7.3**
    """

    @settings(max_examples=100)
    @given(
        snapshots=snapshot_batch(),
        timestamp=valid_iso8601_ms_timestamps(),
    )
    @patch("agent.persistence.boto3")
    def test_all_records_share_same_timestamp(self, mock_boto3, snapshots, timestamp):
        """For any random set of snapshots written in a batch, all DynamoDB items
        written share the same timestamp value.

        **Validates: Requirements 7.5**
        """
        mock_table = MagicMock()
        mock_batch = MagicMock()
        mock_batch.__enter__ = MagicMock(return_value=mock_batch)
        mock_batch.__exit__ = MagicMock(return_value=False)
        mock_table.batch_writer.return_value = mock_batch
        mock_boto3.resource.return_value.Table.return_value = mock_table

        write_market_snapshots("test-table", snapshots, timestamp)

        # Verify all items written have the same timestamp
        assert mock_batch.put_item.call_count == len(snapshots), (
            f"Expected {len(snapshots)} put_item calls, got {mock_batch.put_item.call_count}"
        )

        written_timestamps = set()
        for put_call in mock_batch.put_item.call_args_list:
            item = put_call[1]["Item"]
            written_timestamps.add(item["timestamp"])

        assert len(written_timestamps) == 1, (
            f"All records in a batch must share the same timestamp. "
            f"Found {len(written_timestamps)} distinct timestamps: {written_timestamps}"
        )
        assert written_timestamps.pop() == timestamp, (
            f"All records should have timestamp={timestamp}"
        )

    @settings(max_examples=100)
    @given(timestamp=valid_iso8601_ms_timestamps())
    def test_timestamp_is_valid_iso8601_with_millisecond_precision(self, timestamp):
        """The timestamp used for market snapshots is a valid ISO 8601 string
        with millisecond precision.

        **Validates: Requirements 7.3**
        """
        # Verify format matches ISO 8601 with millisecond precision
        assert ISO_8601_MS_PATTERN.match(timestamp), (
            f"Timestamp '{timestamp}' does not match ISO 8601 with ms precision "
            f"(expected format: YYYY-MM-DDTHH:MM:SS.mmmZ)"
        )

        # Verify it's actually parseable as a valid datetime
        # Strip trailing Z and parse
        parsed = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%S.%fZ")
        assert parsed is not None, f"Failed to parse timestamp: {timestamp}"

        # Verify millisecond component exists (3 digits after decimal)
        ms_part = timestamp.split(".")[1].rstrip("Z")
        assert len(ms_part) == 3, (
            f"Millisecond portion should be exactly 3 digits, got '{ms_part}'"
        )

    @settings(max_examples=100)
    @given(
        snapshots=snapshot_batch(),
        timestamp=valid_iso8601_ms_timestamps(),
    )
    @patch("agent.persistence.boto3")
    def test_timestamp_in_written_records_is_valid_iso8601_ms(
        self, mock_boto3, snapshots, timestamp
    ):
        """For any batch write, the timestamp stored in each DynamoDB item is valid
        ISO 8601 with millisecond precision.

        **Validates: Requirements 7.3, 7.5**
        """
        mock_table = MagicMock()
        mock_batch = MagicMock()
        mock_batch.__enter__ = MagicMock(return_value=mock_batch)
        mock_batch.__exit__ = MagicMock(return_value=False)
        mock_table.batch_writer.return_value = mock_batch
        mock_boto3.resource.return_value.Table.return_value = mock_table

        write_market_snapshots("test-table", snapshots, timestamp)

        for put_call in mock_batch.put_item.call_args_list:
            item = put_call[1]["Item"]
            item_timestamp = item["timestamp"]

            # Verify ISO 8601 format with millisecond precision
            assert ISO_8601_MS_PATTERN.match(item_timestamp), (
                f"Written record timestamp '{item_timestamp}' does not match "
                f"ISO 8601 with ms precision"
            )

            # Verify parseable
            parsed = datetime.strptime(item_timestamp, "%Y-%m-%dT%H:%M:%S.%fZ")
            assert parsed is not None

    @settings(max_examples=100)
    @given(
        snapshots=snapshot_batch(),
        timestamp=valid_iso8601_ms_timestamps(),
    )
    @patch("agent.persistence.boto3")
    def test_batch_record_count_matches_input(self, mock_boto3, snapshots, timestamp):
        """For any set of snapshots, the number of records written equals the input count.

        This ensures no records are silently dropped or duplicated within a batch,
        supporting consistency of the batch write.

        **Validates: Requirements 7.5**
        """
        mock_table = MagicMock()
        mock_batch = MagicMock()
        mock_batch.__enter__ = MagicMock(return_value=mock_batch)
        mock_batch.__exit__ = MagicMock(return_value=False)
        mock_table.batch_writer.return_value = mock_batch
        mock_boto3.resource.return_value.Table.return_value = mock_table

        write_market_snapshots("test-table", snapshots, timestamp)

        assert mock_batch.put_item.call_count == len(snapshots), (
            f"Expected {len(snapshots)} records written, "
            f"got {mock_batch.put_item.call_count}"
        )
