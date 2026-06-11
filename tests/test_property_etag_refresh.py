"""Property-based tests for ETag-based watchlist refresh idempotence (Property 7).

**Validates: Requirements 4.7, 4.8**

Property 7: ETag-based watchlist refresh idempotence
For any sequence of get_streamed_quotes calls where the S3 ETag has not changed,
the subscription set shall remain identical. When the ETag changes, the new
subscription set shall reflect the updated symbols.json content.
"""

import json
from unittest.mock import MagicMock, patch

from hypothesis import given, settings, assume
from hypothesis.strategies import (
    composite,
    lists,
    text,
    booleans,
    integers,
    sampled_from,
)

from mcp_server.watchlist import check_etag, load_symbols


# --- Strategies ---

ALPHA_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


@composite
def etag_strings(draw):
    """Generate random ETag strings resembling S3 ETags (quoted hex hashes)."""
    # S3 ETags are typically quoted hex strings like '"abc123def456"'
    hex_chars = "0123456789abcdef"
    length = draw(integers(min_value=8, max_value=32))
    hex_str = draw(text(alphabet=hex_chars, min_size=length, max_size=length))
    return f'"{hex_str}"'


@composite
def valid_ticker_symbols(draw):
    """Generate valid uppercase ticker symbols (1-10 alpha chars)."""
    length = draw(integers(min_value=1, max_value=10))
    ticker = draw(text(alphabet=ALPHA_UPPER, min_size=length, max_size=length))
    return ticker


@composite
def symbol_lists(draw):
    """Generate lists of 1-50 valid ticker symbols."""
    symbols = draw(lists(
        valid_ticker_symbols(),
        min_size=1,
        max_size=50,
        unique=True,
    ))
    return symbols


@composite
def etag_check_sequences(draw):
    """Generate sequences of ETag values where some are unchanged and some changed.

    Returns a list of (new_etag, changed: bool) tuples where changed indicates
    whether this etag differs from the 'current' one.
    """
    current_etag = draw(etag_strings())
    sequence_length = draw(integers(min_value=2, max_value=10))

    sequence = []
    for _ in range(sequence_length):
        changed = draw(booleans())
        if changed:
            new_etag = draw(etag_strings())
            # Ensure it's actually different
            assume(new_etag != current_etag)
            sequence.append((new_etag, True))
            current_etag = new_etag
        else:
            sequence.append((current_etag, False))

    return sequence


# --- Property Tests ---

class TestEtagRefreshIdempotenceProperty:
    """Property 7: ETag-based watchlist refresh idempotence.

    **Validates: Requirements 4.7, 4.8**
    """

    @settings(max_examples=100)
    @given(
        current_etag=etag_strings(),
    )
    @patch("mcp_server.watchlist.boto3.client")
    def test_unchanged_etag_returns_false(self, mock_boto3_client, current_etag: str):
        """When S3 ETag matches current ETag, check_etag returns False (no change).

        This means the subscription set should remain identical — no refresh needed.
        """
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.head_object.return_value = {"ETag": current_etag}

        result = check_etag("test-bucket", "config/symbols.json", current_etag)

        assert result is False, (
            f"check_etag should return False when ETag unchanged. "
            f"Current: {current_etag}"
        )

    @settings(max_examples=100)
    @given(
        current_etag=etag_strings(),
        new_etag=etag_strings(),
    )
    @patch("mcp_server.watchlist.boto3.client")
    def test_changed_etag_returns_true(self, mock_boto3_client, current_etag: str, new_etag: str):
        """When S3 ETag differs from current ETag, check_etag returns True (changed).

        This means a refresh is needed — subscription set must be updated.
        """
        assume(current_etag != new_etag)

        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.head_object.return_value = {"ETag": new_etag}

        result = check_etag("test-bucket", "config/symbols.json", current_etag)

        assert result is True, (
            f"check_etag should return True when ETag changed. "
            f"Current: {current_etag}, New: {new_etag}"
        )

    @settings(max_examples=100)
    @given(symbols=symbol_lists())
    @patch("mcp_server.watchlist.boto3.client")
    def test_unchanged_etag_preserves_subscription_set(self, mock_boto3_client, symbols: list[str]):
        """When ETag is unchanged, repeated loads produce the same symbol set.

        Simulates the scenario: load symbols initially, then check ETag (unchanged),
        verifying that the subscription set remains identical without re-reading.
        """
        etag = '"initial_etag_abc123"'

        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3

        # First load: returns symbols and etag
        mock_s3.get_object.return_value = {
            "ETag": etag,
            "Body": MagicMock(read=MagicMock(return_value=json.dumps(symbols).encode())),
        }

        initial_symbols, initial_etag = load_symbols("test-bucket", "config/symbols.json")

        # Now check ETag — it hasn't changed
        mock_s3.head_object.return_value = {"ETag": etag}
        changed = check_etag("test-bucket", "config/symbols.json", initial_etag)

        assert changed is False, "ETag should not have changed"

        # Since ETag hasn't changed, subscription set remains identical
        # Re-loading with same ETag should produce same result
        mock_s3.get_object.return_value = {
            "ETag": etag,
            "Body": MagicMock(read=MagicMock(return_value=json.dumps(symbols).encode())),
        }

        reloaded_symbols, reloaded_etag = load_symbols("test-bucket", "config/symbols.json")

        assert initial_symbols == reloaded_symbols, (
            f"Subscription set should be identical when ETag unchanged. "
            f"Initial: {initial_symbols}, Reloaded: {reloaded_symbols}"
        )
        assert initial_etag == reloaded_etag

    @settings(max_examples=100)
    @given(
        initial_symbols=symbol_lists(),
        new_symbols=symbol_lists(),
        initial_etag=etag_strings(),
        new_etag=etag_strings(),
    )
    @patch("mcp_server.watchlist.boto3.client")
    def test_changed_etag_produces_new_subscription_set(
        self, mock_boto3_client,
        initial_symbols: list[str],
        new_symbols: list[str],
        initial_etag: str,
        new_etag: str,
    ):
        """When ETag changes, re-loading symbols produces subscription set matching new content.

        Simulates: initial load, ETag changes, re-load produces new symbol set.
        """
        assume(initial_etag != new_etag)

        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3

        # Initial load
        mock_s3.get_object.return_value = {
            "ETag": initial_etag,
            "Body": MagicMock(read=MagicMock(return_value=json.dumps(initial_symbols).encode())),
        }
        loaded_initial, stored_etag = load_symbols("test-bucket", "config/symbols.json")

        # Check ETag — it has changed
        mock_s3.head_object.return_value = {"ETag": new_etag}
        changed = check_etag("test-bucket", "config/symbols.json", stored_etag)

        assert changed is True, "ETag should have changed"

        # Re-load with new content
        mock_s3.get_object.return_value = {
            "ETag": new_etag,
            "Body": MagicMock(read=MagicMock(return_value=json.dumps(new_symbols).encode())),
        }
        loaded_new, loaded_new_etag = load_symbols("test-bucket", "config/symbols.json")

        # New subscription set should match the new symbols.json content
        assert loaded_new == new_symbols, (
            f"After ETag change, subscription set should match new symbols.json content. "
            f"Expected: {new_symbols}, Got: {loaded_new}"
        )
        assert loaded_new_etag == new_etag

    @settings(max_examples=100)
    @given(sequence=etag_check_sequences())
    @patch("mcp_server.watchlist.boto3.client")
    def test_etag_sequence_consistency(self, mock_boto3_client, sequence):
        """For any sequence of ETag checks, unchanged ETags always return False
        and changed ETags always return True — the result is deterministic.
        """
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3

        # Track the 'current' ETag as the system would
        current_stored_etag = sequence[0][0] if not sequence[0][1] else '"start_etag"'

        for new_etag, expected_changed in sequence:
            mock_s3.head_object.return_value = {"ETag": new_etag}

            result = check_etag("test-bucket", "config/symbols.json", current_stored_etag)

            if expected_changed:
                # When ETag is known to be different, check_etag must return True
                if new_etag != current_stored_etag:
                    assert result is True, (
                        f"Expected True for changed ETag. "
                        f"Stored: {current_stored_etag}, New: {new_etag}"
                    )
                # Update stored ETag after detecting change (simulates refresh)
                current_stored_etag = new_etag
            else:
                # When ETag is unchanged, check_etag must return False
                assert result is False, (
                    f"Expected False for unchanged ETag. "
                    f"Stored: {current_stored_etag}, New: {new_etag}"
                )

    @settings(max_examples=100)
    @given(
        symbols=symbol_lists(),
        etag=etag_strings(),
    )
    @patch("mcp_server.watchlist.boto3.client")
    def test_load_symbols_idempotent_with_same_content(
        self, mock_boto3_client, symbols: list[str], etag: str
    ):
        """Loading the same symbols.json content multiple times produces identical results.

        This verifies that the subscription set is deterministic for a given content.
        """
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3

        content = json.dumps(symbols).encode()

        # Load multiple times with same content
        mock_s3.get_object.return_value = {
            "ETag": etag,
            "Body": MagicMock(read=MagicMock(return_value=content)),
        }
        result1, etag1 = load_symbols("test-bucket", "config/symbols.json")

        mock_s3.get_object.return_value = {
            "ETag": etag,
            "Body": MagicMock(read=MagicMock(return_value=content)),
        }
        result2, etag2 = load_symbols("test-bucket", "config/symbols.json")

        assert result1 == result2, (
            f"Same content should produce same symbols. "
            f"First: {result1}, Second: {result2}"
        )
        assert etag1 == etag2

    @settings(max_examples=100)
    @given(current_etag=etag_strings())
    @patch("mcp_server.watchlist.boto3.client")
    def test_etag_check_error_retains_subscriptions(self, mock_boto3_client, current_etag: str):
        """When ETag check fails (S3 error), check_etag returns False.

        Per Requirement 4.9: If the S3 ETag check fails, retain current subscriptions unchanged.
        """
        from botocore.exceptions import ClientError

        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.head_object.side_effect = ClientError(
            {"Error": {"Code": "InternalError", "Message": "Service error"}},
            "HeadObject"
        )

        result = check_etag("test-bucket", "config/symbols.json", current_etag)

        assert result is False, (
            "check_etag should return False on error, retaining current subscriptions"
        )
