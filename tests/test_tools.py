"""Unit tests for mcp_server/tools.py MCP tool definitions."""

import asyncio
from unittest.mock import MagicMock, patch, AsyncMock

import pytest

from mcp_server.models import EquityQuote, OptionQuote, WatchlistState
from mcp_server.streaming import StreamingDataStore, StreamingManager
import mcp_server.tools as tools_module
from mcp_server.tools import (
    init_tools,
    register_tools,
    _check_and_refresh_watchlist,
)


@pytest.fixture
def data_store():
    """Create a StreamingDataStore with some test data."""
    store = StreamingDataStore()
    store.update_equity_quote("AAPL", bid=150.0, ask=150.50, last=150.25)
    store.update_equity_quote("MSFT", bid=380.0, ask=380.50, last=380.25)
    store.update_option_quote("AAPL_071825C150", bid=5.00, ask=5.20)
    store.update_option_quote("MSFT_071825P380", bid=3.00, ask=3.30)
    return store


@pytest.fixture
def watchlist_state():
    """Create a WatchlistState."""
    return WatchlistState(
        symbols=["AAPL", "MSFT"],
        etag='"abc123"',
        equity_subscriptions=["AAPL", "MSFT"],
        option_subscriptions=["AAPL_071825C150", "MSFT_071825P380"],
    )


@pytest.fixture
def streaming_manager(data_store):
    """Create a StreamingManager."""
    return StreamingManager(data_store)


@pytest.fixture
def mock_schwab_client():
    """Create a mock schwab client."""
    client = MagicMock()
    return client


@pytest.fixture
def fastmcp_app():
    """Create a FastMCP app for testing."""
    from fastmcp import FastMCP
    return FastMCP("test-trading")


@pytest.fixture
def setup_tools(fastmcp_app, mock_schwab_client, data_store, watchlist_state, streaming_manager):
    """Initialize and register tools for testing."""
    init_tools(
        fastmcp_app=fastmcp_app,
        schwab_client=mock_schwab_client,
        account_hash="test_hash_123",
        data_store=data_store,
        watchlist_state=watchlist_state,
        streaming_manager=streaming_manager,
        s3_bucket="test-bucket",
        s3_symbols_key="config/symbols.json",
    )
    register_tools(fastmcp_app)
    return fastmcp_app


class TestGetAccountBalances:
    """Tests for get_account_balances tool."""

    @pytest.mark.asyncio
    async def test_returns_buying_power(self, setup_tools, mock_schwab_client):
        """get_account_balances returns option buying power as numeric value."""
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "securitiesAccount": {
                "currentBalances": {
                    "optionBuyingPower": 5000.00,
                }
            }
        }
        mock_schwab_client.get_account.return_value = mock_response

        result = await setup_tools.call_tool("get_account_balances", {})
        data = result.structured_content

        assert data == {"buying_power": 5000.00}
        mock_schwab_client.get_account.assert_called_once_with("test_hash_123")

    @pytest.mark.asyncio
    async def test_returns_error_on_http_failure(self, setup_tools, mock_schwab_client):
        """get_account_balances returns error on non-200 response."""
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_schwab_client.get_account.return_value = mock_response

        result = await setup_tools.call_tool("get_account_balances", {})
        data = result.structured_content
        assert "error" in data

    @pytest.mark.asyncio
    async def test_returns_error_on_exception(self, setup_tools, mock_schwab_client):
        """get_account_balances returns error on exception."""
        mock_schwab_client.get_account.side_effect = Exception("Connection failed")

        result = await setup_tools.call_tool("get_account_balances", {})
        data = result.structured_content
        assert "error" in data
        assert "Connection failed" in data["error"]


class TestGetStreamedQuotes:
    """Tests for get_streamed_quotes tool."""

    @pytest.mark.asyncio
    @patch("mcp_server.tools._check_and_refresh_watchlist", new_callable=AsyncMock)
    async def test_returns_available_quotes(self, mock_refresh, setup_tools, data_store):
        """get_streamed_quotes returns bid/ask/last for available symbols."""
        result = await setup_tools.call_tool(
            "get_streamed_quotes", {"symbols": ["AAPL", "MSFT"]}
        )
        data = result.structured_content

        assert "AAPL" in data["quotes"]
        assert data["quotes"]["AAPL"]["bid"] == 150.0
        assert data["quotes"]["AAPL"]["ask"] == 150.50
        assert data["quotes"]["AAPL"]["last"] == 150.25
        assert "MSFT" in data["quotes"]
        assert data["unavailable_symbols"] == []

    @pytest.mark.asyncio
    @patch("mcp_server.tools._check_and_refresh_watchlist", new_callable=AsyncMock)
    async def test_omits_unavailable_symbols(self, mock_refresh, setup_tools, data_store):
        """Symbols with no data are omitted and listed as unavailable."""
        result = await setup_tools.call_tool(
            "get_streamed_quotes", {"symbols": ["AAPL", "GOOG", "TSLA"]}
        )
        data = result.structured_content

        assert "AAPL" in data["quotes"]
        assert "GOOG" not in data["quotes"]
        assert "TSLA" not in data["quotes"]
        assert set(data["unavailable_symbols"]) == {"GOOG", "TSLA"}

    @pytest.mark.asyncio
    @patch("mcp_server.tools._check_and_refresh_watchlist", new_callable=AsyncMock)
    async def test_limits_to_50_symbols(self, mock_refresh, setup_tools, data_store):
        """get_streamed_quotes limits input to 50 symbols."""
        symbols = [f"SYM{i}" for i in range(60)]
        result = await setup_tools.call_tool(
            "get_streamed_quotes", {"symbols": symbols}
        )
        data = result.structured_content

        # All 50 truncated symbols should be in unavailable since none have data
        assert len(data["unavailable_symbols"]) == 50


class TestGetStreamedOptionQuotes:
    """Tests for get_streamed_option_quotes tool."""

    @pytest.mark.asyncio
    @patch("mcp_server.tools._check_and_refresh_watchlist", new_callable=AsyncMock)
    async def test_returns_available_option_quotes(self, mock_refresh, setup_tools, data_store):
        """get_streamed_option_quotes returns bid/ask for available contracts."""
        result = await setup_tools.call_tool(
            "get_streamed_option_quotes",
            {"symbols": ["AAPL_071825C150", "MSFT_071825P380"]},
        )
        data = result.structured_content

        assert "AAPL_071825C150" in data["quotes"]
        assert data["quotes"]["AAPL_071825C150"]["bid"] == 5.00
        assert data["quotes"]["AAPL_071825C150"]["ask"] == 5.20
        assert data["unavailable_symbols"] == []

    @pytest.mark.asyncio
    @patch("mcp_server.tools._check_and_refresh_watchlist", new_callable=AsyncMock)
    async def test_omits_unavailable_option_symbols(self, mock_refresh, setup_tools, data_store):
        """Option symbols with no data are omitted and listed as unavailable."""
        result = await setup_tools.call_tool(
            "get_streamed_option_quotes",
            {"symbols": ["AAPL_071825C150", "FAKE_071825C100"]},
        )
        data = result.structured_content

        assert "AAPL_071825C150" in data["quotes"]
        assert "FAKE_071825C100" not in data["quotes"]
        assert data["unavailable_symbols"] == ["FAKE_071825C100"]


class TestPlaceOrder:
    """Tests for place_order tool."""

    @pytest.mark.asyncio
    async def test_returns_violations_for_invalid_params(self, setup_tools, mock_schwab_client):
        """place_order validates params and returns all violations."""
        result = await setup_tools.call_tool(
            "place_order",
            {
                "symbol": "",
                "spread_type": "invalid",
                "long_leg_contract": "",
                "short_leg_contract": "",
                "num_contracts": 0,
                "limit_price": -1.0,
            },
        )
        data = result.structured_content

        assert data["error"] == "Order validation failed"
        assert len(data["violations"]) > 0
        # Should not submit to Schwab
        mock_schwab_client.place_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_submits_valid_order(self, setup_tools, mock_schwab_client):
        """place_order submits when all params are valid."""
        mock_response = MagicMock()
        mock_response.status_code = 201
        mock_response.headers = {"Location": "https://api.schwab.com/orders/12345"}
        mock_schwab_client.place_order.return_value = mock_response

        result = await setup_tools.call_tool(
            "place_order",
            {
                "symbol": "AAPL",
                "spread_type": "debit",
                "long_leg_contract": "AAPL  250718C00150000",
                "short_leg_contract": "AAPL  250718C00155000",
                "num_contracts": 1,
                "limit_price": 2.50,
            },
        )
        data = result.structured_content

        assert "order_id" in data
        mock_schwab_client.place_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_rejection_reason(self, setup_tools, mock_schwab_client):
        """place_order returns rejection_reason on order rejection."""
        mock_response = MagicMock()
        mock_response.status_code = 400
        mock_response.json.return_value = {"message": "Insufficient buying power"}
        mock_response.text = "Insufficient buying power"
        mock_schwab_client.place_order.return_value = mock_response

        result = await setup_tools.call_tool(
            "place_order",
            {
                "symbol": "AAPL",
                "spread_type": "credit",
                "long_leg_contract": "AAPL  250718C00155000",
                "short_leg_contract": "AAPL  250718C00150000",
                "num_contracts": 5,
                "limit_price": 1.50,
            },
        )
        data = result.structured_content

        assert "rejection_reason" in data


class TestCheckAndRefreshWatchlist:
    """Tests for the ETag check and refresh logic."""

    @pytest.mark.asyncio
    @patch("mcp_server.tools.check_etag")
    async def test_no_refresh_when_etag_unchanged(self, mock_check, setup_tools, watchlist_state):
        """No refresh occurs when ETag is unchanged."""
        mock_check.return_value = False

        await _check_and_refresh_watchlist()

        # Watchlist state should be unchanged
        assert watchlist_state.symbols == ["AAPL", "MSFT"]

    @pytest.mark.asyncio
    @patch("mcp_server.tools.resolve_option_chains")
    @patch("mcp_server.tools.load_symbols")
    @patch("mcp_server.tools.check_etag")
    async def test_refreshes_on_etag_change(
        self, mock_check, mock_load, mock_resolve, setup_tools, watchlist_state, streaming_manager
    ):
        """Refresh occurs when ETag changes."""
        mock_check.return_value = True
        mock_load.return_value = (["GOOG", "NVDA"], '"new_etag"')
        mock_resolve.return_value = {
            "GOOG": (["GOOG_C1"], ["GOOG_P1"]),
            "NVDA": (["NVDA_C1"], []),
        }

        # Mock resubscribe
        streaming_manager.resubscribe = AsyncMock()

        await _check_and_refresh_watchlist()

        assert watchlist_state.symbols == ["GOOG", "NVDA"]
        assert watchlist_state.etag == '"new_etag"'
        streaming_manager.resubscribe.assert_called_once()

    @pytest.mark.asyncio
    @patch("mcp_server.tools.check_etag")
    async def test_retains_subscriptions_on_etag_check_failure(
        self, mock_check, setup_tools, watchlist_state
    ):
        """Current subscriptions retained when ETag check raises exception."""
        mock_check.side_effect = Exception("S3 error")

        await _check_and_refresh_watchlist()

        # State should be unchanged
        assert watchlist_state.symbols == ["AAPL", "MSFT"]
        assert watchlist_state.etag == '"abc123"'
