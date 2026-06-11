"""MCP tool definitions for the trading server.

Exposes FastMCP tools for account balances, streamed quotes, and order placement.
Tools reference shared state (client, data_store, watchlist_state, streaming_manager)
via module-level globals that are set during server initialization.
"""

import logging
from typing import Any

from fastmcp import FastMCP

from .models import WatchlistState
from .orders import validate_order_params, build_vertical_spread_order, submit_order
from .streaming import StreamingDataStore, StreamingManager
from .watchlist import check_etag, load_symbols, resolve_option_chains

logger = logging.getLogger(__name__)

# Module-level shared state, set during server initialization
mcp: FastMCP | None = None
_schwab_client: Any = None
_account_hash: str = ""
_data_store: StreamingDataStore | None = None
_watchlist_state: WatchlistState | None = None
_streaming_manager: StreamingManager | None = None
_s3_bucket: str = ""
_s3_symbols_key: str = "config/symbols.json"


def init_tools(
    fastmcp_app: FastMCP,
    schwab_client: Any,
    account_hash: str,
    data_store: StreamingDataStore,
    watchlist_state: WatchlistState,
    streaming_manager: StreamingManager,
    s3_bucket: str,
    s3_symbols_key: str = "config/symbols.json",
) -> None:
    """Initialize module-level shared state for MCP tools.

    Must be called during server startup before any tool invocations.

    Args:
        fastmcp_app: The FastMCP application instance.
        schwab_client: Authenticated schwab-py client.
        account_hash: Schwab account hash for API calls.
        data_store: The StreamingDataStore with real-time quotes.
        watchlist_state: Current watchlist state with symbols and ETag.
        streaming_manager: The StreamingManager for resubscription.
        s3_bucket: S3 bucket name containing symbols.json.
        s3_symbols_key: S3 key for symbols.json (default: config/symbols.json).
    """
    global mcp, _schwab_client, _account_hash, _data_store
    global _watchlist_state, _streaming_manager, _s3_bucket, _s3_symbols_key

    mcp = fastmcp_app
    _schwab_client = schwab_client
    _account_hash = account_hash
    _data_store = data_store
    _watchlist_state = watchlist_state
    _streaming_manager = streaming_manager
    _s3_bucket = s3_bucket
    _s3_symbols_key = s3_symbols_key


def register_tools(fastmcp_app: FastMCP) -> None:
    """Register all MCP tools with the FastMCP application.

    This function registers the tool functions as decorators on the app.
    Must be called after init_tools() sets up shared state.
    """

    @fastmcp_app.tool()
    async def get_account_balances() -> dict:
        """Returns current option buying power as a numeric dollar value."""
        try:
            response = _schwab_client.get_account(_account_hash)

            if response.status_code != 200:
                return {
                    "error": f"Failed to retrieve account data: HTTP {response.status_code}"
                }

            account_data = response.json()

            # Navigate the Schwab account response structure
            current_balances = (
                account_data
                .get("securitiesAccount", {})
                .get("currentBalances", {})
            )
            buying_power = current_balances.get("optionBuyingPower", 0.0)

            return {"buying_power": float(buying_power)}

        except Exception as e:
            logger.error("get_account_balances failed: %s", str(e))
            return {"error": str(e)}

    @fastmcp_app.tool()
    async def get_streamed_quotes(symbols: list[str]) -> dict:
        """Returns latest bid, ask, last for up to 50 equity symbols.

        Checks the S3 ETag before responding. If the watchlist has changed,
        reloads symbols, resolves option chains, and resubscribes.
        Symbols with no data in the store are omitted from the response
        and listed in unavailable_symbols.
        """
        # Perform ETag check and refresh if needed
        await _check_and_refresh_watchlist()

        # Limit to 50 symbols
        requested = symbols[:50]

        # Read from data store
        quotes = _data_store.get_equity_quotes(requested)

        # Build response with available data
        available = {}
        for sym, quote in quotes.items():
            available[sym] = {
                "bid": quote.bid,
                "ask": quote.ask,
                "last": quote.last,
            }

        # Determine unavailable symbols
        unavailable = [s for s in requested if s not in quotes]

        return {
            "quotes": available,
            "unavailable_symbols": unavailable,
        }

    @fastmcp_app.tool()
    async def get_streamed_option_quotes(symbols: list[str]) -> dict:
        """Returns latest bid, ask for up to 50 option contract symbols.

        Checks the S3 ETag before responding. If the watchlist has changed,
        reloads symbols, resolves option chains, and resubscribes.
        Symbols with no data in the store are omitted from the response
        and listed in unavailable_symbols.
        """
        # Perform ETag check and refresh if needed
        await _check_and_refresh_watchlist()

        # Limit to 50 symbols
        requested = symbols[:50]

        # Read from data store
        quotes = _data_store.get_option_quotes(requested)

        # Build response with available data
        available = {}
        for sym, quote in quotes.items():
            available[sym] = {
                "bid": quote.bid,
                "ask": quote.ask,
            }

        # Determine unavailable symbols
        unavailable = [s for s in requested if s not in quotes]

        return {
            "quotes": available,
            "unavailable_symbols": unavailable,
        }

    @fastmcp_app.tool()
    async def place_order(
        symbol: str,
        spread_type: str,
        long_leg_contract: str,
        short_leg_contract: str,
        num_contracts: int,
        limit_price: float,
    ) -> dict:
        """Places a vertical spread limit order. Returns order_id or rejection.

        Validates all parameters before submitting. If any parameter is invalid,
        returns a comprehensive error listing all violations without submitting.
        """
        # Validate parameters first
        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg_contract,
            short_leg=short_leg_contract,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )

        if violations:
            return {
                "error": "Order validation failed",
                "violations": violations,
            }

        # Build the order
        try:
            order = build_vertical_spread_order(
                symbol=symbol,
                spread_type=spread_type,
                long_leg=long_leg_contract,
                short_leg=short_leg_contract,
                num_contracts=num_contracts,
                limit_price=limit_price,
            )
        except Exception as e:
            logger.error("Order build failed: %s", str(e))
            return {"error": f"Failed to build order: {str(e)}"}

        # Submit the order
        result = submit_order(_schwab_client, _account_hash, order)
        return result


async def _check_and_refresh_watchlist() -> None:
    """Check ETag and refresh watchlist subscriptions if symbols.json has changed.

    If the ETag has changed:
    1. Reload symbols from S3
    2. Resolve fresh option chains
    3. Resubscribe the streaming manager with updated symbols

    On any failure during refresh, retain current subscriptions unchanged.
    """
    try:
        etag_changed = check_etag(_s3_bucket, _s3_symbols_key, _watchlist_state.etag)
    except Exception as e:
        logger.error("ETag check failed, retaining current subscriptions: %s", e)
        return

    if not etag_changed:
        return

    logger.info("Watchlist ETag changed, refreshing subscriptions")

    try:
        # Reload symbols
        new_symbols, new_etag = load_symbols(_s3_bucket, _s3_symbols_key)

        if not new_symbols:
            # Empty or invalid symbols.json - terminate subscriptions
            logger.error("Refreshed symbols.json is empty, terminating subscriptions")
            await _streaming_manager.resubscribe([], [])
            _watchlist_state.symbols = []
            _watchlist_state.etag = new_etag
            _watchlist_state.equity_subscriptions = []
            _watchlist_state.option_subscriptions = []
            return

        # Resolve option chains for new symbols
        chain_results = resolve_option_chains(_schwab_client, new_symbols)

        # Collect all option symbols
        all_option_symbols = []
        for _sym, (calls, puts) in chain_results.items():
            all_option_symbols.extend(calls)
            all_option_symbols.extend(puts)

        # Resubscribe with new symbols
        await _streaming_manager.resubscribe(new_symbols, all_option_symbols)

        # Update watchlist state
        _watchlist_state.symbols = new_symbols
        _watchlist_state.etag = new_etag
        _watchlist_state.equity_subscriptions = new_symbols
        _watchlist_state.option_subscriptions = all_option_symbols

        logger.info(
            "Watchlist refreshed: %d equities, %d options",
            len(new_symbols),
            len(all_option_symbols),
        )

    except Exception as e:
        logger.error(
            "Watchlist refresh failed, retaining current subscriptions: %s", e
        )
