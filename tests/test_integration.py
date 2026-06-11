"""Integration tests for end-to-end interactions between agent and MCP server.

Tests verify:
1. MCP server startup sequence (mock S3 and Schwab API)
2. Agent reasoning cycle end-to-end (mock MCP tools and Bedrock)
3. Full flow: agent discovers MCP → connects → gets quotes → makes decision → places order
4. Error scenarios: MCP unavailable, token expired, streaming data stale
5. Graceful shutdown during various states

All tests use unittest.mock to avoid real AWS/API calls.
"""

import asyncio
import json
import signal
import socket
from unittest.mock import (
    AsyncMock,
    MagicMock,
    patch,
)

import pytest

from agent.discovery import discover_mcp_endpoint
from agent.models import TradeDecision
from agent.persistence import write_market_snapshots, write_trade_decision
from mcp_server.models import WatchlistState
from mcp_server.streaming import StreamingDataStore, StreamingManager
from mcp_server.token_manager import download_token, parse_token_path, upload_token


# ---------------------------------------------------------------------------
# 1. MCP Server Startup Sequence Tests
# ---------------------------------------------------------------------------


class TestMCPServerStartup:
    """Tests for the MCP server startup sequence with mocked S3 and Schwab."""

    @patch("mcp_server.token_manager.boto3")
    def test_download_token_success(self, mock_boto3):
        """Test successful token download from S3."""
        mock_s3 = MagicMock()
        mock_boto3.client.return_value = mock_s3

        local_path = download_token("my-bucket", "tokens/token.json")

        mock_s3.download_file.assert_called_once_with(
            "my-bucket", "tokens/token.json", local_path
        )
        assert local_path.endswith("schwab_token.json")

    @patch("mcp_server.token_manager.boto3")
    def test_download_token_not_found_exits(self, mock_boto3):
        """Test that missing token in S3 causes SystemExit."""
        from botocore.exceptions import ClientError

        mock_s3 = MagicMock()
        mock_boto3.client.return_value = mock_s3
        mock_s3.download_file.side_effect = ClientError(
            {"Error": {"Code": "404", "Message": "Not Found"}}, "GetObject"
        )

        with pytest.raises(SystemExit) as exc_info:
            download_token("my-bucket", "tokens/token.json")
        assert exc_info.value.code == 1

    @patch("mcp_server.token_manager.boto3")
    def test_upload_token_success(self, mock_boto3):
        """Test successful token upload to S3."""
        mock_s3 = MagicMock()
        mock_boto3.client.return_value = mock_s3

        upload_token("/tmp/token.json", "my-bucket", "tokens/token.json")

        mock_s3.upload_file.assert_called_once_with(
            "/tmp/token.json", "my-bucket", "tokens/token.json"
        )

    def test_parse_token_path_valid(self):
        """Test parsing valid SCHWAB_TOKEN_PATH."""
        bucket, key = parse_token_path("my-bucket/tokens/token.json")
        assert bucket == "my-bucket"
        assert key == "tokens/token.json"

    def test_parse_token_path_invalid(self):
        """Test parsing invalid SCHWAB_TOKEN_PATH raises ValueError."""
        with pytest.raises(ValueError):
            parse_token_path("no-slash-here")

    @patch("mcp_server.token_manager.boto3")
    def test_token_sync_retries_on_failure(self, mock_boto3):
        """Test that token sync continues on upload failure."""
        from botocore.exceptions import ClientError

        mock_s3 = MagicMock()
        mock_boto3.client.return_value = mock_s3

        # First call fails, second succeeds
        mock_s3.upload_file.side_effect = [
            ClientError(
                {"Error": {"Code": "500", "Message": "Internal"}}, "PutObject"
            ),
            None,
        ]

        from mcp_server.token_manager import start_token_sync

        async def run_sync():
            task = asyncio.create_task(
                start_token_sync("/tmp/token.json", "bucket", "key", interval=0.01)
            )
            await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(run_sync())
        # Should have been called multiple times (first failed, subsequent worked)
        assert mock_s3.upload_file.call_count >= 2

    @pytest.mark.asyncio
    @patch("mcp_server.main._get_env")
    @patch("mcp_server.main.download_token")
    @patch("mcp_server.main.init_schwab_client")
    @patch("mcp_server.main.load_symbols")
    @patch("mcp_server.main.resolve_option_chains")
    @patch("mcp_server.main.StreamingManager")
    @patch("mcp_server.main.FastMCP")
    @patch("mcp_server.main.init_tools")
    @patch("mcp_server.main.register_tools")
    @patch("mcp_server.main.start_token_sync")
    @patch("mcp_server.main.parse_token_path")
    async def test_startup_sequence_completes(
        self,
        mock_parse_path,
        mock_sync,
        mock_register,
        mock_init_tools,
        mock_fastmcp,
        mock_streaming_mgr_cls,
        mock_resolve_chains,
        mock_load_symbols,
        mock_init_client,
        mock_download,
        mock_get_env,
    ):
        """Test the full MCP server startup sequence completes."""
        mock_parse_path.return_value = ("bucket", "tokens/token.json")
        mock_get_env.side_effect = lambda name: {
            "SCHWAB_TOKEN_PATH": "bucket/tokens/token.json",
            "SCHWAB_API_KEY": "key",
            "SCHWAB_SECRET": "secret",
            "SCHWAB_CALLBACK_URL": "http://callback",
            "SCHWAB_ACCOUNT_HASH": "hash123",
            "S3_BUCKET": "my-bucket",
        }[name]
        mock_download.return_value = "/tmp/token.json"
        mock_init_client.return_value = MagicMock()
        mock_load_symbols.return_value = (["AAPL", "MSFT"], "etag-1")
        mock_resolve_chains.return_value = {
            "AAPL": (["AAPL_C1", "AAPL_C2"], ["AAPL_P1"]),
            "MSFT": (["MSFT_C1"], ["MSFT_P1", "MSFT_P2"]),
        }

        mock_streaming_mgr = AsyncMock()
        mock_streaming_mgr_cls.return_value = mock_streaming_mgr

        mock_app = MagicMock()
        mock_fastmcp.return_value = mock_app

        from mcp_server.main import startup

        result = await startup()

        # Verify the startup sequence was executed
        mock_download.assert_called_once()
        mock_init_client.assert_called_once()
        mock_load_symbols.assert_called_once()
        mock_resolve_chains.assert_called_once()
        mock_streaming_mgr.start_websocket.assert_called_once()


# ---------------------------------------------------------------------------
# 2. Agent Reasoning Cycle End-to-End Tests
# ---------------------------------------------------------------------------


class TestAgentReasoningCycle:
    """Tests for the agent reasoning cycle with mocked MCP tools and Bedrock."""

    @pytest.mark.asyncio
    @patch("agent.reasoning.is_market_open", return_value=False)
    async def test_cycle_skips_when_market_closed(self, mock_market):
        """Test that reasoning cycle returns None when market is closed."""
        from agent.reasoning import run_reasoning_cycle

        mock_agent = AsyncMock()
        result = await run_reasoning_cycle(
            mock_agent, "session-123", "snapshots_table", "decisions_table"
        )
        assert result is None
        mock_agent.ainvoke.assert_not_called()

    @pytest.mark.asyncio
    @patch("agent.reasoning.is_market_open", return_value=True)
    async def test_cycle_skips_on_balance_failure(self, mock_market):
        """Test that reasoning cycle skips when get_account_balances fails."""
        from agent.reasoning import run_reasoning_cycle

        mock_agent = AsyncMock()
        mock_agent.ainvoke.side_effect = Exception("Schwab API error")

        result = await run_reasoning_cycle(
            mock_agent, "session-123", "snapshots_table", "decisions_table"
        )
        assert result is None

    @pytest.mark.asyncio
    @patch("agent.reasoning.is_market_open", return_value=True)
    @patch("agent.reasoning.write_market_snapshots")
    @patch("agent.reasoning.write_trade_decision")
    async def test_cycle_real_trade_with_sufficient_buying_power(
        self, mock_write_decision, mock_write_snapshots, mock_market
    ):
        """Test full cycle with buying_power >= 1000 produces real trade."""
        from agent.reasoning import run_reasoning_cycle

        mock_agent = AsyncMock()

        # First call: get_account_balances - return buying power via tool message
        balance_msg = MagicMock()
        balance_msg.type = "tool"
        balance_msg.content = json.dumps({"buying_power": 5000.0})
        balance_msg.name = "get_account_balances"

        # Second call: get_streamed_quotes
        quotes_msg = MagicMock()
        quotes_msg.type = "tool"
        quotes_msg.content = json.dumps({"AAPL": {"bid": 150.0, "ask": 151.0, "last": 150.5}})
        quotes_msg.name = "get_streamed_quotes"

        # Third call: trade reasoning with place_order
        ai_msg = MagicMock()
        ai_msg.type = "ai"
        ai_msg.content = "I'll place a debit spread on AAPL"
        ai_msg.tool_calls = [
            {
                "name": "place_order",
                "args": {
                    "symbol": "AAPL",
                    "spread_type": "debit",
                    "long_leg_contract": "AAPL_012025C150",
                    "short_leg_contract": "AAPL_012025C155",
                    "num_contracts": 2,
                    "limit_price": 1.50,
                },
            }
        ]
        order_msg = MagicMock()
        order_msg.type = "tool"
        order_msg.content = json.dumps({"order_id": "ORDER123"})
        order_msg.name = "place_order"

        mock_agent.ainvoke.side_effect = [
            {"messages": [balance_msg]},
            {"messages": [quotes_msg]},
            {"messages": [ai_msg, order_msg]},
        ]

        result = await run_reasoning_cycle(
            mock_agent, "session-123", "snapshots_table", "decisions_table"
        )

        assert result is not None
        assert result["trade_type"] == "real"
        assert result["buying_power"] == 5000.0

    @pytest.mark.asyncio
    @patch("agent.reasoning.is_market_open", return_value=True)
    @patch("agent.reasoning.write_market_snapshots")
    @patch("agent.reasoning.write_trade_decision")
    async def test_cycle_shadow_trade_with_low_buying_power(
        self, mock_write_decision, mock_write_snapshots, mock_market
    ):
        """Test cycle with buying_power < 1000 produces shadow trade."""
        from agent.reasoning import run_reasoning_cycle

        mock_agent = AsyncMock()

        # Balance response with low buying power
        balance_msg = MagicMock()
        balance_msg.type = "tool"
        balance_msg.content = json.dumps({"buying_power": 500.0})
        balance_msg.name = "get_account_balances"

        # Quotes response
        quotes_msg = MagicMock()
        quotes_msg.type = "tool"
        quotes_msg.content = json.dumps({"AAPL": {"bid": 150.0, "ask": 151.0, "last": 150.5}})
        quotes_msg.name = "get_streamed_quotes"

        # Shadow trade - AI reasons but does NOT call place_order
        ai_msg = MagicMock()
        ai_msg.type = "ai"
        ai_msg.content = (
            "With buying power of $500, this is a shadow trade. "
            "I would place a debit spread on AAPL. "
            "Long AAPL_012025C150, short AAPL_012025C155, "
            "2 contracts at limit_price: $1.50"
        )
        ai_msg.tool_calls = []

        mock_agent.ainvoke.side_effect = [
            {"messages": [balance_msg]},
            {"messages": [quotes_msg]},
            {"messages": [ai_msg]},
        ]

        result = await run_reasoning_cycle(
            mock_agent, "session-123", "snapshots_table", "decisions_table"
        )

        assert result is not None
        assert result["trade_type"] == "shadow"
        assert result["buying_power"] == 500.0

    @pytest.mark.asyncio
    @patch("agent.reasoning.is_market_open", return_value=True)
    async def test_cycle_skips_on_timeout(self, mock_market):
        """Test that reasoning cycle skips on MCP tool timeout."""
        from agent.reasoning import run_reasoning_cycle

        mock_agent = AsyncMock()
        mock_agent.ainvoke.side_effect = asyncio.TimeoutError("Timed out")

        result = await run_reasoning_cycle(
            mock_agent, "session-123", "snapshots_table", "decisions_table"
        )
        assert result is None


# ---------------------------------------------------------------------------
# 3. Full Flow Integration Tests
# ---------------------------------------------------------------------------


class TestFullFlow:
    """Test the full flow: discovery → connection → quotes → decision → order."""

    @patch("agent.discovery.socket.getaddrinfo")
    def test_agent_discovers_mcp_server(self, mock_getaddrinfo):
        """Test Cloud Map DNS resolution succeeds on first attempt."""
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.1.50", 8000))
        ]

        url = discover_mcp_endpoint(
            namespace="trading.local",
            service="mcp-server",
            port=8000,
            max_attempts=5,
            retry_interval=0.01,
        )

        assert url == "http://10.0.1.50:8000/sse"
        mock_getaddrinfo.assert_called_once()

    @patch("agent.discovery.socket.getaddrinfo")
    def test_agent_discovers_mcp_after_retries(self, mock_getaddrinfo):
        """Test Cloud Map DNS resolution succeeds after initial failures."""
        mock_getaddrinfo.side_effect = [
            socket.gaierror("DNS resolution failed"),
            socket.gaierror("DNS resolution failed"),
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.1.50", 8000))],
        ]

        url = discover_mcp_endpoint(
            namespace="trading.local",
            service="mcp-server",
            port=8000,
            max_attempts=5,
            retry_interval=0.01,
        )

        assert url == "http://10.0.1.50:8000/sse"
        assert mock_getaddrinfo.call_count == 3

    def test_streaming_data_store_integration(self):
        """Test that StreamingDataStore correctly stores and retrieves quotes."""
        store = StreamingDataStore()

        # Simulate WebSocket updates
        store.update_equity_quote("AAPL", bid=150.0, ask=151.0, last=150.5)
        store.update_equity_quote("MSFT", bid=300.0, ask=301.0, last=300.5)
        store.update_option_quote("AAPL_C150", bid=2.50, ask=2.70)

        # Retrieve like the tool handler would
        equity_quotes = store.get_equity_quotes(["AAPL", "MSFT", "GOOG"])
        option_quotes = store.get_option_quotes(["AAPL_C150", "AAPL_P150"])

        assert "AAPL" in equity_quotes
        assert "MSFT" in equity_quotes
        assert "GOOG" not in equity_quotes  # No data for GOOG
        assert equity_quotes["AAPL"].bid == 150.0
        assert equity_quotes["AAPL"].ask == 151.0

        assert "AAPL_C150" in option_quotes
        assert "AAPL_P150" not in option_quotes

    @patch("agent.persistence.boto3")
    def test_market_snapshots_write_integration(self, mock_boto3):
        """Test that market snapshots are written to DynamoDB with correct schema."""
        mock_table = MagicMock()
        mock_resource = MagicMock()
        mock_resource.Table.return_value = mock_table
        mock_boto3.resource.return_value = mock_resource

        # Mock the batch_writer context manager
        mock_batch = MagicMock()
        mock_table.batch_writer.return_value.__enter__ = MagicMock(return_value=mock_batch)
        mock_table.batch_writer.return_value.__exit__ = MagicMock(return_value=False)

        snapshots = [
            {"symbol": "AAPL", "record_type": "equity", "bid": 150.0, "ask": 151.0, "last": 150.5},
            {"symbol": "MSFT", "record_type": "equity", "bid": 300.0, "ask": 301.0, "last": 300.5},
            {"symbol": "AAPL_C150", "record_type": "option", "bid": 2.50, "ask": 2.70},
        ]
        timestamp = "2025-01-15T10:30:00.123Z"

        write_market_snapshots("market_snapshots", snapshots, timestamp)

        assert mock_batch.put_item.call_count == 3
        # Verify first item structure
        first_call_item = mock_batch.put_item.call_args_list[0][1]["Item"]
        assert first_call_item["symbol"] == "AAPL"
        assert first_call_item["timestamp"] == timestamp
        assert first_call_item["record_type"] == "equity"

    @patch("agent.persistence.boto3")
    def test_trade_decision_write_integration(self, mock_boto3):
        """Test that trade decisions are written to DynamoDB correctly."""
        mock_table = MagicMock()
        mock_resource = MagicMock()
        mock_resource.Table.return_value = mock_table
        mock_boto3.resource.return_value = mock_resource

        decision = TradeDecision(
            session_id="sess-123",
            timestamp="2025-01-15T10:30:00.123Z",
            buying_power=5000.0,
            reasoning_chain="AI analyzed spreads and chose AAPL debit spread",
            trade_type="real",
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL_012025C150",
            short_leg="AAPL_012025C155",
            num_contracts=2,
            limit_price=1.50,
            order_id="ORDER123",
        )

        write_trade_decision("trade_decisions", decision)

        mock_table.put_item.assert_called_once()
        item = mock_table.put_item.call_args[1]["Item"]
        assert item["session_id"] == "sess-123"
        assert item["trade_type"] == "real"
        assert item["symbol"] == "AAPL"
        assert item["order_id"] == "ORDER123"

    def test_full_flow_data_store_to_quotes_response(self):
        """Test the flow from data store population to tool-like response."""
        store = StreamingDataStore()

        # Populate like WebSocket would
        store.update_equity_quote("AAPL", 150.0, 151.0, 150.5)
        store.update_equity_quote("MSFT", 300.0, 301.0, 300.5)

        # Simulate get_streamed_quotes tool logic
        requested = ["AAPL", "MSFT", "GOOG"]
        quotes = store.get_equity_quotes(requested)

        available = {}
        for sym, quote in quotes.items():
            available[sym] = {"bid": quote.bid, "ask": quote.ask, "last": quote.last}

        unavailable = [s for s in requested if s not in quotes]

        response = {"quotes": available, "unavailable_symbols": unavailable}

        assert "AAPL" in response["quotes"]
        assert "MSFT" in response["quotes"]
        assert response["quotes"]["AAPL"]["bid"] == 150.0
        assert "GOOG" in response["unavailable_symbols"]
        assert len(response["unavailable_symbols"]) == 1


# ---------------------------------------------------------------------------
# 4. Error Scenario Tests
# ---------------------------------------------------------------------------


class TestErrorScenarios:
    """Test error scenarios: MCP unavailable, token expired, data stale."""

    @patch("agent.discovery.socket.getaddrinfo")
    @patch("agent.discovery.time.sleep")
    def test_mcp_unavailable_exits_after_retries(self, mock_sleep, mock_getaddrinfo):
        """Test that MCP unavailability causes SystemExit after all retries."""
        mock_getaddrinfo.side_effect = socket.gaierror("DNS resolution failed")

        with pytest.raises(SystemExit) as exc_info:
            discover_mcp_endpoint(
                namespace="trading.local",
                service="mcp-server",
                max_attempts=3,
                retry_interval=0.01,
                max_timeout=60.0,
            )
        assert exc_info.value.code == 1

    @patch("mcp_server.token_manager.boto3")
    def test_token_expired_s3_download_error(self, mock_boto3):
        """Test that S3 error during token download causes SystemExit."""
        from botocore.exceptions import ClientError

        mock_s3 = MagicMock()
        mock_boto3.client.return_value = mock_s3
        mock_s3.download_file.side_effect = ClientError(
            {"Error": {"Code": "403", "Message": "Access Denied"}}, "GetObject"
        )

        with pytest.raises(SystemExit):
            download_token("bucket", "tokens/token.json")

    @pytest.mark.asyncio
    @patch("agent.reasoning.is_market_open", return_value=True)
    async def test_bedrock_error_skips_cycle(self, mock_market):
        """Test that Bedrock API errors cause cycle skip."""
        from agent.reasoning import run_reasoning_cycle

        mock_agent = AsyncMock()

        # First call succeeds (get balance)
        balance_msg = MagicMock()
        balance_msg.type = "tool"
        balance_msg.content = json.dumps({"buying_power": 5000.0})
        balance_msg.name = "get_account_balances"

        # Second call fails (get quotes - Bedrock error)
        mock_agent.ainvoke.side_effect = [
            {"messages": [balance_msg]},
            RuntimeError("Bedrock model invocation error"),
        ]

        result = await run_reasoning_cycle(
            mock_agent, "session-123", "snapshots_table", "decisions_table"
        )
        assert result is None

    @patch("agent.persistence.boto3")
    def test_dynamodb_write_failure_retries(self, mock_boto3):
        """Test DynamoDB write retries 3 times then logs failure."""
        from botocore.exceptions import ClientError

        mock_table = MagicMock()
        mock_resource = MagicMock()
        mock_resource.Table.return_value = mock_table
        mock_boto3.resource.return_value = mock_resource
        mock_table.put_item.side_effect = ClientError(
            {"Error": {"Code": "500", "Message": "Internal Error"}},
            "PutItem",
        )

        decision = TradeDecision(
            session_id="sess-123",
            timestamp="2025-01-15T10:30:00.123Z",
            buying_power=5000.0,
            reasoning_chain="test",
            trade_type="real",
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL_C150",
            short_leg="AAPL_C155",
            num_contracts=1,
            limit_price=1.0,
        )

        # Should not raise - logs error and continues
        with patch("agent.persistence.time.sleep"):
            write_trade_decision("trade_decisions", decision)

        # Should have retried 3 times
        assert mock_table.put_item.call_count == 3

    def test_streaming_data_stale_returns_empty(self):
        """Test that requesting quotes with no data returns empty."""
        store = StreamingDataStore()

        # No data populated - simulates stale/disconnected state
        quotes = store.get_equity_quotes(["AAPL", "MSFT"])
        assert quotes == {}

        option_quotes = store.get_option_quotes(["AAPL_C150"])
        assert option_quotes == {}

    @pytest.mark.asyncio
    @patch("agent.reasoning.is_market_open", return_value=True)
    @patch("agent.reasoning.write_market_snapshots")
    @patch("agent.reasoning.write_trade_decision")
    async def test_snapshot_write_failure_continues_cycle(
        self, mock_write_decision, mock_write_snapshots, mock_market
    ):
        """Test that snapshot write failure doesn't abort the cycle."""
        from agent.reasoning import run_reasoning_cycle

        mock_write_snapshots.side_effect = Exception("DynamoDB unavailable")

        mock_agent = AsyncMock()

        # Balance
        balance_msg = MagicMock()
        balance_msg.type = "tool"
        balance_msg.content = json.dumps({"buying_power": 5000.0})
        balance_msg.name = "get_account_balances"

        # Quotes
        quotes_msg = MagicMock()
        quotes_msg.type = "tool"
        quotes_msg.content = json.dumps({"AAPL": {"bid": 150.0, "ask": 151.0, "last": 150.5}})
        quotes_msg.name = "get_streamed_quotes"

        # Trade reasoning
        ai_msg = MagicMock()
        ai_msg.type = "ai"
        ai_msg.content = "Placing debit spread on AAPL with 2 contracts at limit_price: $1.50"
        ai_msg.tool_calls = [
            {
                "name": "place_order",
                "args": {
                    "symbol": "AAPL",
                    "spread_type": "debit",
                    "long_leg_contract": "AAPL_C150",
                    "short_leg_contract": "AAPL_C155",
                    "num_contracts": 2,
                    "limit_price": 1.50,
                },
            }
        ]
        order_msg = MagicMock()
        order_msg.type = "tool"
        order_msg.content = json.dumps({"order_id": "ORD456"})
        order_msg.name = "place_order"

        mock_agent.ainvoke.side_effect = [
            {"messages": [balance_msg]},
            {"messages": [quotes_msg]},
            {"messages": [ai_msg, order_msg]},
        ]

        result = await run_reasoning_cycle(
            mock_agent, "session-123", "snapshots_table", "decisions_table"
        )

        # Cycle should still complete despite snapshot failure
        assert result is not None
        assert result["trade_type"] == "real"


# ---------------------------------------------------------------------------
# 5. Graceful Shutdown Tests
# ---------------------------------------------------------------------------


class TestGracefulShutdown:
    """Test graceful shutdown during various agent states."""

    @pytest.mark.asyncio
    async def test_streaming_manager_stop(self):
        """Test StreamingManager stops cleanly."""
        store = StreamingDataStore()
        manager = StreamingManager(store)

        # Manually set running state without real WebSocket
        manager._running = True
        manager._task = asyncio.create_task(asyncio.sleep(100))

        await manager.stop()

        assert manager._running is False
        assert manager._task is None

    @pytest.mark.asyncio
    async def test_shutdown_event_interrupts_sleep(self):
        """Test that shutdown event interrupts the interruptible sleep."""
        from agent.main import _interruptible_sleep

        shutdown_event = asyncio.Event()

        # Set the event after a short delay
        async def set_event():
            await asyncio.sleep(0.01)
            shutdown_event.set()

        asyncio.create_task(set_event())

        # Should return True (shutdown requested) much before 10 seconds
        result = await _interruptible_sleep(10.0, shutdown_event)
        assert result is True

    @pytest.mark.asyncio
    async def test_interruptible_sleep_completes_normally(self):
        """Test that interruptible sleep returns False when not interrupted."""
        from agent.main import _interruptible_sleep

        shutdown_event = asyncio.Event()  # Never set

        result = await _interruptible_sleep(0.01, shutdown_event)
        assert result is False

    @pytest.mark.asyncio
    async def test_streaming_data_store_clear_on_resubscribe(self):
        """Test that data store is cleared during resubscription."""
        store = StreamingDataStore()
        manager = StreamingManager(store)

        # Populate store
        store.update_equity_quote("AAPL", 150.0, 151.0, 150.5)
        store.update_option_quote("AAPL_C150", 2.50, 2.70)

        assert store.get_equity_quotes(["AAPL"]) != {}

        # Resubscribe (no active stream client)
        await manager.resubscribe(["MSFT"], ["MSFT_C300"])

        # Old data should be cleared
        assert store.get_equity_quotes(["AAPL"]) == {}
        assert store.get_option_quotes(["AAPL_C150"]) == {}

    def test_signal_handler_sets_event(self):
        """Test that the signal handler sets the shutdown event."""
        from agent.main import _handle_shutdown_signal, _shutdown_event
        import agent.main

        # Set up the module-level event
        agent.main._shutdown_event = asyncio.Event()

        _handle_shutdown_signal(signal.SIGTERM, None)

        assert agent.main._shutdown_event.is_set()

        # Reset
        agent.main._shutdown_event = None


# ---------------------------------------------------------------------------
# Additional Integration Tests
# ---------------------------------------------------------------------------


class TestOrderConstruction:
    """Test order parameter validation and construction integration."""

    def test_validate_order_params_all_valid(self):
        """Test that valid parameters pass validation."""
        from mcp_server.orders import validate_order_params

        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL_012025C150",
            short_leg="AAPL_012025C155",
            num_contracts=5,
            limit_price=1.50,
        )
        assert violations == []

    def test_validate_order_params_multiple_violations(self):
        """Test that multiple invalid params are all reported."""
        from mcp_server.orders import validate_order_params

        violations = validate_order_params(
            symbol="",
            spread_type="invalid",
            long_leg="",
            short_leg="",
            num_contracts=0,
            limit_price=-1.0,
        )
        # Should report all violations
        assert len(violations) >= 4

    def test_watchlist_state_creation(self):
        """Test WatchlistState properly tracks subscriptions."""
        state = WatchlistState(
            symbols=["AAPL", "MSFT"],
            etag="etag-1",
            equity_subscriptions=["AAPL", "MSFT"],
            option_subscriptions=["AAPL_C150", "MSFT_C300"],
        )

        assert state.symbols == ["AAPL", "MSFT"]
        assert state.etag == "etag-1"
        assert len(state.option_subscriptions) == 2
