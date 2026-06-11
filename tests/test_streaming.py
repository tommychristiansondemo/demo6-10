"""Unit tests for the streaming module."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_server.streaming import StreamingDataStore, StreamingManager


class TestStreamingDataStore:
    """Tests for the StreamingDataStore class."""

    def test_update_and_get_equity_quote(self):
        store = StreamingDataStore()
        store.update_equity_quote("AAPL", bid=150.0, ask=150.5, last=150.25)

        result = store.get_equity_quotes(["AAPL"])
        assert "AAPL" in result
        assert result["AAPL"].symbol == "AAPL"
        assert result["AAPL"].bid == 150.0
        assert result["AAPL"].ask == 150.5
        assert result["AAPL"].last == 150.25
        assert isinstance(result["AAPL"].timestamp, datetime)

    def test_update_and_get_option_quote(self):
        store = StreamingDataStore()
        store.update_option_quote("AAPL_012025C150", bid=5.0, ask=5.5)

        result = store.get_option_quotes(["AAPL_012025C150"])
        assert "AAPL_012025C150" in result
        assert result["AAPL_012025C150"].contract_symbol == "AAPL_012025C150"
        assert result["AAPL_012025C150"].bid == 5.0
        assert result["AAPL_012025C150"].ask == 5.5

    def test_latest_value_wins_equity(self):
        store = StreamingDataStore()
        store.update_equity_quote("AAPL", bid=150.0, ask=150.5, last=150.25)
        store.update_equity_quote("AAPL", bid=151.0, ask=151.5, last=151.25)

        result = store.get_equity_quotes(["AAPL"])
        assert result["AAPL"].bid == 151.0
        assert result["AAPL"].ask == 151.5
        assert result["AAPL"].last == 151.25

    def test_latest_value_wins_option(self):
        store = StreamingDataStore()
        store.update_option_quote("AAPL_012025C150", bid=5.0, ask=5.5)
        store.update_option_quote("AAPL_012025C150", bid=6.0, ask=6.5)

        result = store.get_option_quotes(["AAPL_012025C150"])
        assert result["AAPL_012025C150"].bid == 6.0
        assert result["AAPL_012025C150"].ask == 6.5

    def test_get_missing_symbols_omitted(self):
        store = StreamingDataStore()
        store.update_equity_quote("AAPL", bid=150.0, ask=150.5, last=150.25)

        result = store.get_equity_quotes(["AAPL", "MSFT", "GOOG"])
        assert "AAPL" in result
        assert "MSFT" not in result
        assert "GOOG" not in result

    def test_get_missing_option_symbols_omitted(self):
        store = StreamingDataStore()
        store.update_option_quote("AAPL_012025C150", bid=5.0, ask=5.5)

        result = store.get_option_quotes(["AAPL_012025C150", "MSFT_012025C200"])
        assert "AAPL_012025C150" in result
        assert "MSFT_012025C200" not in result

    def test_clear_removes_all_data(self):
        store = StreamingDataStore()
        store.update_equity_quote("AAPL", bid=150.0, ask=150.5, last=150.25)
        store.update_option_quote("AAPL_012025C150", bid=5.0, ask=5.5)

        store.clear()

        assert store.get_equity_quotes(["AAPL"]) == {}
        assert store.get_option_quotes(["AAPL_012025C150"]) == {}

    def test_multiple_symbols_stored_independently(self):
        store = StreamingDataStore()
        store.update_equity_quote("AAPL", bid=150.0, ask=150.5, last=150.25)
        store.update_equity_quote("MSFT", bid=300.0, ask=300.5, last=300.25)

        result = store.get_equity_quotes(["AAPL", "MSFT"])
        assert result["AAPL"].bid == 150.0
        assert result["MSFT"].bid == 300.0

    def test_empty_request_returns_empty(self):
        store = StreamingDataStore()
        store.update_equity_quote("AAPL", bid=150.0, ask=150.5, last=150.25)

        assert store.get_equity_quotes([]) == {}
        assert store.get_option_quotes([]) == {}


class TestStreamingManager:
    """Tests for the StreamingManager class."""

    def test_handle_equity_message_updates_store(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)

        message = {
            "content": [
                {"key": "AAPL", "BID_PRICE": 150.0, "ASK_PRICE": 150.5, "LAST_PRICE": 150.25},
                {"key": "MSFT", "BID_PRICE": 300.0, "ASK_PRICE": 300.5, "LAST_PRICE": 300.25},
            ]
        }
        manager._handle_equity_message(message)

        result = store.get_equity_quotes(["AAPL", "MSFT"])
        assert result["AAPL"].bid == 150.0
        assert result["MSFT"].bid == 300.0

    def test_handle_option_message_updates_store(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)

        message = {
            "content": [
                {"key": "AAPL_012025C150", "BID_PRICE": 5.0, "ASK_PRICE": 5.5},
            ]
        }
        manager._handle_option_message(message)

        result = store.get_option_quotes(["AAPL_012025C150"])
        assert result["AAPL_012025C150"].bid == 5.0
        assert result["AAPL_012025C150"].ask == 5.5

    def test_handle_equity_message_missing_key_skipped(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)

        message = {
            "content": [
                {"BID_PRICE": 150.0, "ASK_PRICE": 150.5, "LAST_PRICE": 150.25},
            ]
        }
        manager._handle_equity_message(message)
        assert store.get_equity_quotes(["AAPL"]) == {}

    def test_handle_equity_message_empty_content(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)

        message = {"content": []}
        manager._handle_equity_message(message)
        assert store.get_equity_quotes(["AAPL"]) == {}

    def test_handle_equity_message_no_content_key(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)

        message = {}
        manager._handle_equity_message(message)
        # Should not raise, just return with empty content

    def test_exponential_backoff_parameters(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)

        assert manager.INITIAL_BACKOFF_SECONDS == 1.0
        assert manager.MAX_BACKOFF_SECONDS == 60.0
        assert manager.BACKOFF_MULTIPLIER == 2.0

    @pytest.mark.asyncio
    async def test_unsubscribe_all_with_no_client(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)
        # Should not raise when no stream client exists
        await manager.unsubscribe_all()

    @pytest.mark.asyncio
    async def test_resubscribe_with_no_client_logs_warning(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)
        manager._equity_symbols = ["AAPL"]
        manager._option_symbols = ["AAPL_012025C150"]

        # Should not raise, just log warning
        await manager.resubscribe(["MSFT"], ["MSFT_012025C200"])

    @pytest.mark.asyncio
    async def test_stop_without_running(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)
        # Should not raise when nothing is running
        await manager.stop()

    @pytest.mark.asyncio
    async def test_resubscribe_clears_data_store(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)
        store.update_equity_quote("AAPL", bid=150.0, ask=150.5, last=150.25)
        store.update_option_quote("AAPL_012025C150", bid=5.0, ask=5.5)

        await manager.resubscribe(["MSFT"], ["MSFT_012025C200"])

        # Data should be cleared after resubscribe
        assert store.get_equity_quotes(["AAPL"]) == {}
        assert store.get_option_quotes(["AAPL_012025C150"]) == {}

    @pytest.mark.asyncio
    async def test_unsubscribe_all_calls_unsubs(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)

        mock_stream_client = AsyncMock()
        manager._stream_client = mock_stream_client
        manager._equity_symbols = ["AAPL", "MSFT"]
        manager._option_symbols = ["AAPL_012025C150"]

        await manager.unsubscribe_all()

        mock_stream_client.level_one_equities_unsubs.assert_called_once_with(["AAPL", "MSFT"])
        mock_stream_client.level_one_options_unsubs.assert_called_once_with(["AAPL_012025C150"])
        assert manager._equity_symbols == []
        assert manager._option_symbols == []

    @pytest.mark.asyncio
    async def test_stop_cancels_task_and_logs_out(self):
        store = StreamingDataStore()
        manager = StreamingManager(store)
        manager._running = True

        mock_stream_client = AsyncMock()
        manager._stream_client = mock_stream_client

        # Create a mock task that behaves like a real task
        mock_task = AsyncMock()
        mock_task.done.return_value = False
        mock_task.cancel = MagicMock()

        async def raise_cancelled():
            raise asyncio.CancelledError()

        mock_task.__await__ = raise_cancelled().__await__
        manager._task = mock_task

        await manager.stop()

        assert manager._running is False
        mock_stream_client.logout.assert_called_once()
