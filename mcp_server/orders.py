"""Order construction and submission for vertical spread options trades."""

import logging
import re

from schwab.orders.options import (
    bull_call_vertical_open,
    bull_put_vertical_open,
    bear_call_vertical_open,
    bear_put_vertical_open,
)

logger = logging.getLogger(__name__)


def validate_order_params(
    symbol: str,
    spread_type: str,
    long_leg: str,
    short_leg: str,
    num_contracts: int,
    limit_price: float,
) -> list[str]:
    """Validate all order parameters and return a list of all violations.

    Returns an empty list if all parameters are valid.
    """
    violations = []

    # Check empty fields
    if not symbol or (isinstance(symbol, str) and symbol.strip() == ""):
        violations.append("symbol is required and cannot be empty")

    if not spread_type or (isinstance(spread_type, str) and spread_type.strip() == ""):
        violations.append("spread_type is required and cannot be empty")
    elif spread_type not in ("debit", "credit"):
        violations.append(
            f"spread_type must be 'debit' or 'credit', got '{spread_type}'"
        )

    if not long_leg or (isinstance(long_leg, str) and long_leg.strip() == ""):
        violations.append("long_leg is required and cannot be empty")

    if not short_leg or (isinstance(short_leg, str) and short_leg.strip() == ""):
        violations.append("short_leg is required and cannot be empty")

    # Validate num_contracts
    if num_contracts is None:
        violations.append("num_contracts is required and cannot be empty")
    elif not isinstance(num_contracts, int):
        violations.append("num_contracts must be an integer")
    elif num_contracts < 1 or num_contracts > 100:
        violations.append(
            f"num_contracts must be between 1 and 100, got {num_contracts}"
        )

    # Validate limit_price
    if limit_price is None:
        violations.append("limit_price is required and cannot be empty")
    elif not isinstance(limit_price, (int, float)):
        violations.append("limit_price must be a number")
    elif limit_price < 0.01 or limit_price > 999999.99:
        violations.append(
            f"limit_price must be between 0.01 and 999999.99, got {limit_price}"
        )

    return violations


def build_vertical_spread_order(
    symbol: str,
    spread_type: str,
    long_leg: str,
    short_leg: str,
    num_contracts: int,
    limit_price: float,
):
    """Build a vertical spread order using schwab-py order builder.

    For debit spreads (buying):
      - Bull call spread: buy lower strike call, sell higher strike call
      - Bear put spread: buy higher strike put, sell lower strike put

    For credit spreads (selling):
      - Bear call spread: sell lower strike call, buy higher strike call
      - Bull put spread: sell higher strike put, buy lower strike put

    The function uses the long_leg and short_leg contract symbols directly,
    which already encode the option type (call/put) and strike information.
    """
    # Convert limit_price to string for schwab-py compatibility
    price_str = f"{limit_price:.2f}"

    if spread_type == "debit":
        # Debit spread: we pay premium. Use bull_call_vertical_open for calls,
        # bear_put_vertical_open for puts.
        # Determine if these are calls or puts from the contract symbols.
        if _is_call_contract(long_leg):
            order = bull_call_vertical_open(
                long_call_symbol=long_leg,
                short_call_symbol=short_leg,
                quantity=num_contracts,
                net_debit=price_str,
            )
        else:
            order = bear_put_vertical_open(
                short_put_symbol=short_leg,
                long_put_symbol=long_leg,
                quantity=num_contracts,
                net_debit=price_str,
            )
    else:
        # Credit spread: we receive premium. Use bear_call_vertical_open for calls,
        # bull_put_vertical_open for puts.
        if _is_call_contract(long_leg):
            order = bear_call_vertical_open(
                short_call_symbol=short_leg,
                long_call_symbol=long_leg,
                quantity=num_contracts,
                net_credit=price_str,
            )
        else:
            order = bull_put_vertical_open(
                long_put_symbol=long_leg,
                short_put_symbol=short_leg,
                quantity=num_contracts,
                net_credit=price_str,
            )

    return order


def submit_order(client, account_hash: str, order) -> dict:
    """Submit an order to Schwab and return order_id or rejection_reason.

    Returns:
        {"order_id": str} on success
        {"rejection_reason": str} on failure
    """
    try:
        response = client.place_order(account_hash, order)

        if response.status_code in (200, 201):
            # Extract order ID from Location header
            location = response.headers.get("Location", "")
            order_id = _extract_order_id_from_location(location)
            if order_id:
                return {"order_id": str(order_id)}
            else:
                return {"order_id": "unknown"}
        else:
            # Order was rejected
            try:
                error_data = response.json()
                reason = error_data.get("message", response.text)
            except Exception:
                reason = response.text or f"HTTP {response.status_code}"
            return {"rejection_reason": reason}

    except Exception as e:
        logger.error("Order submission failed: %s", str(e))
        return {"rejection_reason": str(e)}


def _is_call_contract(contract_symbol: str) -> bool:
    """Determine if an option contract symbol represents a call.

    Option symbols follow the format:
    [Underlying padded to 6 chars][YYMMDD][C or P][Strike price]
    """
    # Look for 'C' in the expected position (after the date digits)
    match = re.search(r"\d{6}([CP])", contract_symbol)
    if match:
        return match.group(1) == "C"
    # Fallback: look for 'C' anywhere after digits
    return "C" in contract_symbol.upper()


def _extract_order_id_from_location(location: str) -> str | None:
    """Extract order ID from the Location header URL.

    The Location header format is:
    https://api.schwabapi.com/trader/v1/accounts/{hash}/orders/{order_id}
    """
    match = re.search(r"/orders/(\d+)", location)
    if match:
        return match.group(1)
    return None
