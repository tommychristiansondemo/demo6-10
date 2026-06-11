"""Unit tests for agent/persistence.py."""

import logging
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from agent.constants import MAX_REASONING_KB
from agent.models import TradeDecision
from agent.persistence import (
    MAX_REASONING_BYTES,
    _truncate_reasoning_chain,
    write_market_snapshots,
    write_trade_decision,
)


class TestTruncateReasoningChain:
    """Tests for _truncate_reasoning_chain."""

    def test_short_string_unchanged(self):
        text = "Short reasoning"
        assert _truncate_reasoning_chain(text) == text

    def test_exactly_max_size_unchanged(self):
        text = "a" * MAX_REASONING_BYTES
        assert _truncate_reasoning_chain(text) == text

    def test_over_max_size_truncated(self):
        text = "a" * (MAX_REASONING_BYTES + 100)
        result = _truncate_reasoning_chain(text)
        assert len(result.encode("utf-8")) <= MAX_REASONING_BYTES

    def test_multibyte_characters_not_split(self):
        # Use emoji (4 bytes each in UTF-8)
        text = "\U0001f600" * (MAX_REASONING_BYTES // 4 + 10)
        result = _truncate_reasoning_chain(text)
        # Should be valid UTF-8 and within limit
        encoded = result.encode("utf-8")
        assert len(encoded) <= MAX_REASONING_BYTES
        # Should decode cleanly
        result.encode("utf-8").decode("utf-8")

    def test_empty_string(self):
        assert _truncate_reasoning_chain("") == ""


class TestWriteMarketSnapshots:
    """Tests for write_market_snapshots."""

    @patch("agent.persistence.boto3")
    def test_writes_equity_snapshots(self, mock_boto3):
        mock_table = MagicMock()
        mock_batch = MagicMock()
        mock_batch.__enter__ = MagicMock(return_value=mock_batch)
        mock_batch.__exit__ = MagicMock(return_value=False)
        mock_table.batch_writer.return_value = mock_batch
        mock_boto3.resource.return_value.Table.return_value = mock_table

        snapshots = [
            {"symbol": "AAPL", "bid": 150.0, "ask": 151.0, "last": 150.5, "record_type": "equity"},
            {"symbol": "MSFT", "bid": 300.0, "ask": 301.0, "last": 300.5, "record_type": "equity"},
        ]
        timestamp = "2024-01-15T10:30:00.123Z"

        write_market_snapshots("test-table", snapshots, timestamp)

        assert mock_batch.put_item.call_count == 2
        first_call = mock_batch.put_item.call_args_list[0]
        item = first_call[1]["Item"]
        assert item["symbol"] == "AAPL"
        assert item["timestamp"] == timestamp
        assert item["bid"] == Decimal("150.0")
        assert item["ask"] == Decimal("151.0")
        assert item["last"] == Decimal("150.5")
        assert item["record_type"] == "equity"

    @patch("agent.persistence.boto3")
    def test_writes_option_snapshots_no_last(self, mock_boto3):
        mock_table = MagicMock()
        mock_batch = MagicMock()
        mock_batch.__enter__ = MagicMock(return_value=mock_batch)
        mock_batch.__exit__ = MagicMock(return_value=False)
        mock_table.batch_writer.return_value = mock_batch
        mock_boto3.resource.return_value.Table.return_value = mock_table

        snapshots = [
            {"symbol": "AAPL_012025C150", "bid": 5.0, "ask": 5.5, "last": None, "record_type": "option"},
        ]
        timestamp = "2024-01-15T10:30:00.123Z"

        write_market_snapshots("test-table", snapshots, timestamp)

        item = mock_batch.put_item.call_args_list[0][1]["Item"]
        assert "last" not in item
        assert item["record_type"] == "option"

    @patch("agent.persistence.boto3")
    def test_empty_snapshots_skips_write(self, mock_boto3):
        write_market_snapshots("test-table", [], "2024-01-15T10:30:00.123Z")
        mock_boto3.resource.assert_not_called()

    @patch("agent.persistence.boto3")
    def test_write_failure_logs_and_continues(self, mock_boto3, caplog):
        mock_table = MagicMock()
        mock_batch = MagicMock()
        mock_batch.__enter__ = MagicMock(return_value=mock_batch)
        mock_batch.__exit__ = MagicMock(return_value=False)
        mock_batch.put_item.side_effect = Exception("DynamoDB error")
        mock_table.batch_writer.return_value = mock_batch
        mock_boto3.resource.return_value.Table.return_value = mock_table

        snapshots = [{"symbol": "AAPL", "bid": 150.0, "ask": 151.0, "last": 150.5, "record_type": "equity"}]

        with caplog.at_level(logging.ERROR):
            # Should not raise
            write_market_snapshots("test-table", snapshots, "2024-01-15T10:30:00.123Z")

        assert "Failed to write market snapshots" in caplog.text


class TestWriteTradeDecision:
    """Tests for write_trade_decision."""

    def _make_decision(self, **kwargs) -> TradeDecision:
        defaults = {
            "session_id": "test-session-123",
            "timestamp": "2024-01-15T10:30:00.123Z",
            "buying_power": 5000.0,
            "reasoning_chain": "Agent reasoning steps here",
            "trade_type": "real",
            "symbol": "AAPL",
            "spread_type": "debit",
            "long_leg": "AAPL_012025C145",
            "short_leg": "AAPL_012025C150",
            "num_contracts": 2,
            "limit_price": 1.50,
            "order_id": "12345",
            "rejection_reason": None,
        }
        defaults.update(kwargs)
        return TradeDecision(**defaults)

    @patch("agent.persistence.boto3")
    def test_successful_write(self, mock_boto3):
        mock_table = MagicMock()
        mock_boto3.resource.return_value.Table.return_value = mock_table

        decision = self._make_decision()
        write_trade_decision("test-table", decision)

        mock_table.put_item.assert_called_once()
        item = mock_table.put_item.call_args[1]["Item"]
        assert item["session_id"] == "test-session-123"
        assert item["timestamp"] == "2024-01-15T10:30:00.123Z"
        assert item["buying_power"] == Decimal("5000.0")
        assert item["trade_type"] == "real"
        assert item["order_id"] == "12345"
        assert "rejection_reason" not in item

    @patch("agent.persistence.boto3")
    def test_shadow_trade_no_order_id(self, mock_boto3):
        mock_table = MagicMock()
        mock_boto3.resource.return_value.Table.return_value = mock_table

        decision = self._make_decision(trade_type="shadow", order_id=None)
        write_trade_decision("test-table", decision)

        item = mock_table.put_item.call_args[1]["Item"]
        assert item["trade_type"] == "shadow"
        assert "order_id" not in item

    @patch("agent.persistence.time.sleep")
    @patch("agent.persistence.boto3")
    def test_retries_on_failure(self, mock_boto3, mock_sleep):
        mock_table = MagicMock()
        mock_table.put_item.side_effect = [
            Exception("Transient error"),
            Exception("Transient error"),
            None,  # Success on 3rd attempt
        ]
        mock_boto3.resource.return_value.Table.return_value = mock_table

        decision = self._make_decision()
        write_trade_decision("test-table", decision)

        assert mock_table.put_item.call_count == 3
        assert mock_sleep.call_count == 2
        # Exponential backoff: 1s, 2s
        mock_sleep.assert_any_call(1)
        mock_sleep.assert_any_call(2)

    @patch("agent.persistence.time.sleep")
    @patch("agent.persistence.boto3")
    def test_logs_final_failure_after_3_retries(self, mock_boto3, mock_sleep, caplog):
        mock_table = MagicMock()
        mock_table.put_item.side_effect = Exception("Persistent error")
        mock_boto3.resource.return_value.Table.return_value = mock_table

        decision = self._make_decision()

        with caplog.at_level(logging.ERROR):
            # Should not raise
            write_trade_decision("test-table", decision)

        assert mock_table.put_item.call_count == 3
        assert "Trade decision write failed after 3 retries" in caplog.text

    @patch("agent.persistence.boto3")
    def test_truncates_large_reasoning_chain(self, mock_boto3):
        mock_table = MagicMock()
        mock_boto3.resource.return_value.Table.return_value = mock_table

        large_reasoning = "x" * (MAX_REASONING_BYTES + 1000)
        decision = self._make_decision(reasoning_chain=large_reasoning)
        write_trade_decision("test-table", decision)

        item = mock_table.put_item.call_args[1]["Item"]
        assert len(item["reasoning_chain"].encode("utf-8")) <= MAX_REASONING_BYTES

    @patch("agent.persistence.boto3")
    def test_includes_rejection_reason_when_present(self, mock_boto3):
        mock_table = MagicMock()
        mock_boto3.resource.return_value.Table.return_value = mock_table

        decision = self._make_decision(
            order_id=None, rejection_reason="Insufficient buying power"
        )
        write_trade_decision("test-table", decision)

        item = mock_table.put_item.call_args[1]["Item"]
        assert "order_id" not in item
        assert item["rejection_reason"] == "Insufficient buying power"
