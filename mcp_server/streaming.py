"""WebSocket streaming module for real-time market data from Schwab.

Manages the WebSocket connection lifecycle, subscription management,
and an in-memory concurrent data store for latest quotes.
"""

import asyncio
import logging
import threading
from datetime import datetime, timezone
from typing import Optional

from .models import EquityQuote, OptionQuote

logger = logging.getLogger(__name__)


class StreamingDataStore:
    """Thread-safe in-memory store for latest equity and option quotes.

    Uses a threading lock to allow safe concurrent reads from MCP tool
    handlers while the WebSocket handler writes updates.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._equity_quotes: dict[str, EquityQuote] = {}
        self._option_quotes: dict[str, OptionQuote] = {}

    def update_equity_quote(self, symbol: str, bid: float, ask: float, last: float) -> None:
        """Update or insert an equity quote (latest-value-wins)."""
        quote = EquityQuote(
            symbol=symbol,
            bid=bid,
            ask=ask,
            last=last,
            timestamp=datetime.now(timezone.utc),
        )
        with self._lock:
            self._equity_quotes[symbol] = quote

    def update_option_quote(self, contract_symbol: str, bid: float, ask: float) -> None:
        """Update or insert an option quote (latest-value-wins)."""
        quote = OptionQuote(
            contract_symbol=contract_symbol,
            bid=bid,
            ask=ask,
            timestamp=datetime.now(timezone.utc),
        )
        with self._lock:
            self._option_quotes[contract_symbol] = quote

    def get_equity_quotes(self, symbols: list[str]) -> dict[str, EquityQuote]:
        """Return equity quotes for the requested symbols that have data."""
        with self._lock:
            return {
                s: self._equity_quotes[s]
                for s in symbols
                if s in self._equity_quotes
            }

    def get_option_quotes(self, symbols: list[str]) -> dict[str, OptionQuote]:
        """Return option quotes for the requested symbols that have data."""
        with self._lock:
            return {
                s: self._option_quotes[s]
                for s in symbols
                if s in self._option_quotes
            }

    def clear(self) -> None:
        """Remove all stored quotes."""
        with self._lock:
            self._equity_quotes.clear()
            self._option_quotes.clear()


class StreamingManager:
    """Manages WebSocket connection, subscriptions, and reconnection logic.

    Wraps the schwab-py StreamClient to handle:
    - Initial connection and subscription
    - Message handling that updates the data store
    - Unsubscription and resubscription for watchlist refresh
    - Automatic reconnection with exponential backoff on disconnect
    """

    # Exponential backoff parameters
    INITIAL_BACKOFF_SECONDS = 1.0
    MAX_BACKOFF_SECONDS = 60.0
    BACKOFF_MULTIPLIER = 2.0

    def __init__(self, data_store: StreamingDataStore):
        self._data_store = data_store
        self._stream_client = None
        self._schwab_client = None
        self._task: Optional[asyncio.Task] = None
        self._equity_symbols: list[str] = []
        self._option_symbols: list[str] = []
        self._running = False
        self._backoff_seconds = self.INITIAL_BACKOFF_SECONDS

    @property
    def is_running(self) -> bool:
        return self._running

    def _handle_equity_message(self, message: dict) -> None:
        """Handle a LEVEL_ONE_EQUITIES message and update data store."""
        try:
            contents = message.get("content", [])
            for item in contents:
                symbol = item.get("key")
                if not symbol:
                    continue
                # schwab-py fields for level one equities
                bid = item.get("BID_PRICE", item.get("1", 0.0))
                ask = item.get("ASK_PRICE", item.get("2", 0.0))
                last = item.get("LAST_PRICE", item.get("3", 0.0))
                self._data_store.update_equity_quote(symbol, bid, ask, last)
        except Exception as e:
            logger.error(f"Error processing equity message: {e}")

    def _handle_option_message(self, message: dict) -> None:
        """Handle a LEVEL_ONE_OPTIONS message and update data store."""
        try:
            contents = message.get("content", [])
            for item in contents:
                contract_symbol = item.get("key")
                if not contract_symbol:
                    continue
                # schwab-py fields for level one options
                bid = item.get("BID_PRICE", item.get("1", 0.0))
                ask = item.get("ASK_PRICE", item.get("2", 0.0))
                self._data_store.update_option_quote(contract_symbol, bid, ask)
        except Exception as e:
            logger.error(f"Error processing option message: {e}")

    async def start_websocket(
        self,
        schwab_client,
        equity_symbols: list[str],
        option_symbols: list[str],
    ) -> None:
        """Start the WebSocket connection and subscribe to symbols.

        Args:
            schwab_client: The schwab-py client instance (used to create StreamClient).
            equity_symbols: List of equity ticker symbols to subscribe.
            option_symbols: List of option contract symbols to subscribe.
        """
        self._schwab_client = schwab_client
        self._equity_symbols = list(equity_symbols)
        self._option_symbols = list(option_symbols)
        self._running = True
        self._backoff_seconds = self.INITIAL_BACKOFF_SECONDS

        self._task = asyncio.create_task(self._run_loop())
        logger.info(
            f"WebSocket streaming started for {len(equity_symbols)} equities, "
            f"{len(option_symbols)} options"
        )

    async def _run_loop(self) -> None:
        """Main loop that connects, subscribes, and handles messages with reconnection."""
        while self._running:
            try:
                await self._connect_and_stream()
            except asyncio.CancelledError:
                logger.info("WebSocket streaming task cancelled")
                break
            except Exception as e:
                if not self._running:
                    break
                logger.error(
                    f"WebSocket disconnected: {e}. "
                    f"Reconnecting in {self._backoff_seconds:.1f}s"
                )
                await asyncio.sleep(self._backoff_seconds)
                # Exponential backoff
                self._backoff_seconds = min(
                    self._backoff_seconds * self.BACKOFF_MULTIPLIER,
                    self.MAX_BACKOFF_SECONDS,
                )

    async def _connect_and_stream(self) -> None:
        """Establish WebSocket connection, subscribe, and process messages."""
        from schwab.streaming import StreamClient

        stream_client = StreamClient(self._schwab_client)
        self._stream_client = stream_client

        await stream_client.login()
        logger.info("WebSocket logged in successfully")

        # Reset backoff on successful connection
        self._backoff_seconds = self.INITIAL_BACKOFF_SECONDS

        # Subscribe to equity quotes
        if self._equity_symbols:
            stream_client.add_level_one_equity_handler(self._handle_equity_message)
            await stream_client.level_one_equities_subs(self._equity_symbols)
            logger.info(f"Subscribed to {len(self._equity_symbols)} equity symbols")

        # Subscribe to option quotes
        if self._option_symbols:
            stream_client.add_level_one_option_handler(self._handle_option_message)
            await stream_client.level_one_options_subs(self._option_symbols)
            logger.info(f"Subscribed to {len(self._option_symbols)} option symbols")

        # Process messages until disconnected
        await stream_client.handle_message()

    async def unsubscribe_all(self) -> None:
        """Unsubscribe from all current WebSocket subscriptions."""
        if self._stream_client is None:
            return

        try:
            if self._equity_symbols:
                await self._stream_client.level_one_equities_unsubs(self._equity_symbols)
                logger.info(f"Unsubscribed from {len(self._equity_symbols)} equity symbols")

            if self._option_symbols:
                await self._stream_client.level_one_options_unsubs(self._option_symbols)
                logger.info(f"Unsubscribed from {len(self._option_symbols)} option symbols")
        except Exception as e:
            logger.error(f"Error during unsubscribe: {e}")

        self._equity_symbols = []
        self._option_symbols = []

    async def resubscribe(
        self, equity_symbols: list[str], option_symbols: list[str]
    ) -> None:
        """Unsubscribe from all current symbols and resubscribe with new ones.

        Used when the watchlist (symbols.json) changes and subscriptions
        need to be refreshed.

        Args:
            equity_symbols: New list of equity symbols to subscribe.
            option_symbols: New list of option contract symbols to subscribe.
        """
        await self.unsubscribe_all()

        # Clear old data since subscriptions have changed
        self._data_store.clear()

        self._equity_symbols = list(equity_symbols)
        self._option_symbols = list(option_symbols)

        if self._stream_client is None:
            logger.warning("Cannot resubscribe: no active stream client")
            return

        try:
            if self._equity_symbols:
                await self._stream_client.level_one_equities_subs(self._equity_symbols)
                logger.info(f"Resubscribed to {len(self._equity_symbols)} equity symbols")

            if self._option_symbols:
                await self._stream_client.level_one_options_subs(self._option_symbols)
                logger.info(f"Resubscribed to {len(self._option_symbols)} option symbols")
        except Exception as e:
            logger.error(f"Error during resubscribe: {e}")

    async def stop(self) -> None:
        """Stop the WebSocket streaming and cancel the background task."""
        self._running = False
        if self._stream_client:
            try:
                await self._stream_client.logout()
            except Exception as e:
                logger.error(f"Error during WebSocket logout: {e}")
            self._stream_client = None

        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

        logger.info("WebSocket streaming stopped")
