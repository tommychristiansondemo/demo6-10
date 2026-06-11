"""Watchlist management: symbols loading, ETag tracking, and option chain resolution."""

import json
import logging
from datetime import date, timedelta
from typing import Any

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)


def load_symbols(bucket: str, key: str) -> tuple[list[str], str]:
    """Load symbols.json from S3 and return parsed symbols list with ETag.

    Reads symbols.json, validates it as a JSON array of 1-50 uppercase tickers
    (1-10 chars each), and returns the valid symbols along with the S3 ETag.

    Args:
        bucket: S3 bucket name.
        key: S3 object key for symbols.json.

    Returns:
        Tuple of (symbols list, etag string). Returns ([], "") on error.
    """
    s3 = boto3.client("s3")
    try:
        response = s3.get_object(Bucket=bucket, Key=key)
        etag = response["ETag"]
        body = response["Body"].read().decode("utf-8")
    except ClientError as e:
        logger.error("Failed to read symbols.json from S3: %s", e)
        return [], ""

    try:
        data = json.loads(body)
    except (json.JSONDecodeError, ValueError) as e:
        logger.error("Failed to parse symbols.json: %s", e)
        return [], ""

    if not isinstance(data, list):
        logger.error("symbols.json is not a JSON array")
        return [], ""

    # Validate and filter tickers
    valid_symbols = []
    for item in data:
        if (
            isinstance(item, str)
            and 1 <= len(item) <= 10
            and item == item.upper()
            and item.isalpha()
        ):
            valid_symbols.append(item)

    if not valid_symbols:
        logger.error("symbols.json contains no valid ticker strings")
        return [], etag

    if len(valid_symbols) > 50:
        valid_symbols = valid_symbols[:50]

    return valid_symbols, etag


def check_etag(bucket: str, key: str, current_etag: str) -> bool:
    """Check if the S3 ETag for symbols.json has changed.

    Args:
        bucket: S3 bucket name.
        key: S3 object key for symbols.json.
        current_etag: The currently stored ETag value.

    Returns:
        True if the ETag has changed, False if unchanged or on error.
    """
    s3 = boto3.client("s3")
    try:
        response = s3.head_object(Bucket=bucket, Key=key)
        new_etag = response["ETag"]
        return new_etag != current_etag
    except ClientError as e:
        logger.error("Failed to check ETag for symbols.json: %s", e)
        return False


def get_monthly_expiration(ref_date: date) -> date:
    """Compute the monthly options expiration date (third Friday).

    Returns the third Friday of the current month if ref_date is on or before
    that Friday, otherwise returns the third Friday of the next month.

    Args:
        ref_date: Reference date to compute expiration from.

    Returns:
        The relevant monthly expiration date (third Friday).
    """
    third_friday = _third_friday_of_month(ref_date.year, ref_date.month)

    if ref_date <= third_friday:
        return third_friday

    # Move to next month
    if ref_date.month == 12:
        next_year = ref_date.year + 1
        next_month = 1
    else:
        next_year = ref_date.year
        next_month = ref_date.month + 1

    return _third_friday_of_month(next_year, next_month)


def _third_friday_of_month(year: int, month: int) -> date:
    """Calculate the third Friday of a given month.

    Args:
        year: The year.
        month: The month (1-12).

    Returns:
        The date of the third Friday.
    """
    # Find the first day of the month
    first_day = date(year, month, 1)
    # Find the first Friday (weekday 4 = Friday)
    days_until_friday = (4 - first_day.weekday()) % 7
    first_friday = first_day + timedelta(days=days_until_friday)
    # Third Friday is 14 days after the first Friday
    third_friday = first_friday + timedelta(days=14)
    return third_friday


def select_itm_options(
    chain: dict[str, Any], current_price: float
) -> tuple[list[str], list[str]]:
    """Select up to 3 ITM calls and 3 ITM puts from an option chain.

    ITM calls: strikes below current price, ordered by decreasing strike
    (least intrinsic value first), max 3.

    ITM puts: strikes above current price, ordered by increasing strike
    (least intrinsic value first), max 3.

    Args:
        chain: Option chain data with 'callExpDateMap' and 'putExpDateMap'
               structured as {expiration: {strike: [contract_info]}}.
        current_price: Current stock price for ITM determination.

    Returns:
        Tuple of (itm_call_symbols, itm_put_symbols).
    """
    itm_calls = []
    itm_puts = []

    # Process calls - ITM calls have strike < current_price
    call_map = chain.get("callExpDateMap", {})
    for _exp_date, strikes in call_map.items():
        for strike_str, contracts in strikes.items():
            strike = float(strike_str)
            if strike < current_price:
                for contract in contracts:
                    symbol = contract.get("symbol", "")
                    if symbol:
                        itm_calls.append((strike, symbol))

    # Process puts - ITM puts have strike > current_price
    put_map = chain.get("putExpDateMap", {})
    for _exp_date, strikes in put_map.items():
        for strike_str, contracts in strikes.items():
            strike = float(strike_str)
            if strike > current_price:
                for contract in contracts:
                    symbol = contract.get("symbol", "")
                    if symbol:
                        itm_puts.append((strike, symbol))

    # Sort calls by decreasing strike (least intrinsic value first)
    itm_calls.sort(key=lambda x: x[0], reverse=True)
    # Sort puts by increasing strike (least intrinsic value first)
    itm_puts.sort(key=lambda x: x[0])

    # Take at most 3 of each
    call_symbols = [symbol for _, symbol in itm_calls[:3]]
    put_symbols = [symbol for _, symbol in itm_puts[:3]]

    return call_symbols, put_symbols


def resolve_option_chains(
    client: Any, symbols: list[str], expiration_date: date | None = None
) -> dict[str, tuple[list[str], list[str]]]:
    """Resolve option chains for all symbols, identifying ITM contracts.

    Makes one REST call per symbol to fetch the option chain and selects
    ITM contracts for the monthly expiration.

    Args:
        client: schwab-py client instance.
        symbols: List of equity ticker symbols.
        expiration_date: Target expiration date. If None, computed from today.

    Returns:
        Dict mapping symbol to (itm_call_symbols, itm_put_symbols).
    """
    if expiration_date is None:
        expiration_date = get_monthly_expiration(date.today())

    results: dict[str, tuple[list[str], list[str]]] = {}

    for symbol in symbols:
        try:
            response = client.get_option_chain(
                symbol,
                from_date=expiration_date,
                to_date=expiration_date,
            )

            if response.status_code != 200:
                logger.error(
                    "Option chain request failed for %s: status %d",
                    symbol,
                    response.status_code,
                )
                results[symbol] = ([], [])
                continue

            chain_data = response.json()
            current_price = chain_data.get("underlyingPrice", 0.0)

            if current_price <= 0:
                logger.warning(
                    "No valid underlying price for %s, skipping option selection",
                    symbol,
                )
                results[symbol] = ([], [])
                continue

            calls, puts = select_itm_options(chain_data, current_price)
            results[symbol] = (calls, puts)

        except Exception as e:
            logger.error("Failed to resolve option chain for %s: %s", symbol, e)
            results[symbol] = ([], [])

    return results
