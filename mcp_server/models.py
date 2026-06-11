"""Data models for the MCP server in-memory data store."""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class EquityQuote:
    """Real-time equity quote from the Schwab WebSocket streamer."""

    symbol: str
    bid: float
    ask: float
    last: float
    timestamp: datetime


@dataclass
class OptionQuote:
    """Real-time option quote from the Schwab WebSocket streamer."""

    contract_symbol: str
    bid: float
    ask: float
    timestamp: datetime


@dataclass
class WatchlistState:
    """Current watchlist state including symbols and subscription tracking."""

    symbols: list[str] = field(default_factory=list)
    etag: str = ""
    equity_subscriptions: list[str] = field(default_factory=list)
    option_subscriptions: list[str] = field(default_factory=list)
