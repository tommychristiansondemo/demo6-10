"""Data models for the trading agent."""

from dataclasses import dataclass
from typing import Optional


@dataclass
class TradeDecision:
    """Record of a trade decision made during a reasoning cycle.

    Written to the trade_decisions DynamoDB table after each cycle
    where trade evaluation occurs (market open, balances retrieved).
    """

    session_id: str
    timestamp: str
    buying_power: float
    reasoning_chain: str
    trade_type: str  # "real" or "shadow"
    symbol: str
    spread_type: str  # "debit" or "credit"
    long_leg: str
    short_leg: str
    num_contracts: int
    limit_price: float
    order_id: Optional[str] = None
    rejection_reason: Optional[str] = None
