"""DynamoDB persistence for market snapshots and trade decisions."""

import json
import logging
import time
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

from agent.constants import MAX_REASONING_KB
from agent.models import TradeDecision

logger = logging.getLogger(__name__)

# Maximum size for reasoning_chain in bytes
MAX_REASONING_BYTES = MAX_REASONING_KB * 1024

# Retry configuration for trade decision writes
MAX_RETRIES = 3
BASE_BACKOFF_SECONDS = 1


def _truncate_reasoning_chain(reasoning_chain: str) -> str:
    """Truncate reasoning_chain to MAX_REASONING_KB (350KB) max.

    Encodes to UTF-8 and truncates at byte boundary, ensuring we don't
    split a multi-byte character.
    """
    encoded = reasoning_chain.encode("utf-8")
    if len(encoded) <= MAX_REASONING_BYTES:
        return reasoning_chain
    truncated = encoded[:MAX_REASONING_BYTES].decode("utf-8", errors="ignore")
    logger.info(
        "Truncated reasoning_chain from %d bytes to %d bytes",
        len(encoded),
        len(truncated.encode("utf-8")),
    )
    return truncated


def _convert_to_dynamodb_item(item: dict[str, Any]) -> dict[str, Any]:
    """Convert Python dict to DynamoDB-compatible item (handles floats -> Decimal)."""
    converted = {}
    for key, value in item.items():
        if value is None:
            continue
        if isinstance(value, float):
            converted[key] = Decimal(str(value))
        elif isinstance(value, int):
            converted[key] = value
        else:
            converted[key] = value
    return converted


def write_market_snapshots(
    table_name: str,
    snapshots: list[dict[str, Any]],
    timestamp: str,
) -> None:
    """Write market snapshots to DynamoDB using BatchWriteItem.

    All records share the same timestamp. On failure, logs the error
    and continues (non-critical).

    Args:
        table_name: DynamoDB table name for market_snapshots.
        snapshots: List of snapshot dicts with symbol, bid, ask, last (optional),
                   and record_type fields.
        timestamp: ISO 8601 timestamp with millisecond precision shared by all records.
    """
    if not snapshots:
        logger.info("No market snapshots to write")
        return

    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    try:
        with table.batch_writer() as batch:
            for snapshot in snapshots:
                item = {
                    "symbol": snapshot["symbol"],
                    "timestamp": timestamp,
                    "record_type": snapshot["record_type"],
                }
                # Add price fields
                if "bid" in snapshot:
                    item["bid"] = Decimal(str(snapshot["bid"]))
                if "ask" in snapshot:
                    item["ask"] = Decimal(str(snapshot["ask"]))
                if "last" in snapshot and snapshot["last"] is not None:
                    item["last"] = Decimal(str(snapshot["last"]))

                batch.put_item(Item=item)

        logger.info(
            "Successfully wrote %d market snapshots with timestamp %s",
            len(snapshots),
            timestamp,
        )
    except (ClientError, Exception) as e:
        logger.error(
            "Failed to write market snapshots: %s",
            str(e),
            extra={
                "table_name": table_name,
                "snapshot_count": len(snapshots),
                "timestamp": timestamp,
            },
        )


def write_trade_decision(table_name: str, decision: TradeDecision) -> None:
    """Write a trade decision to DynamoDB with retry logic.

    Retries up to 3 times with exponential backoff (1s, 2s, 4s).
    Truncates reasoning_chain to 350KB max before writing.
    On final failure after all retries, logs the error and continues.

    Args:
        table_name: DynamoDB table name for trade_decisions.
        decision: TradeDecision dataclass instance to persist.
    """
    # Truncate reasoning_chain before write
    truncated_reasoning = _truncate_reasoning_chain(decision.reasoning_chain)

    # Build the item
    item = {
        "session_id": decision.session_id,
        "timestamp": decision.timestamp,
        "buying_power": Decimal(str(decision.buying_power)),
        "reasoning_chain": truncated_reasoning,
        "trade_type": decision.trade_type,
        "symbol": decision.symbol,
        "spread_type": decision.spread_type,
        "long_leg": decision.long_leg,
        "short_leg": decision.short_leg,
        "num_contracts": decision.num_contracts,
        "limit_price": Decimal(str(decision.limit_price)),
    }

    # Add optional fields
    if decision.order_id is not None:
        item["order_id"] = decision.order_id
    if decision.rejection_reason is not None:
        item["rejection_reason"] = decision.rejection_reason

    dynamodb = boto3.resource("dynamodb")
    table = dynamodb.Table(table_name)

    last_error = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            table.put_item(Item=item)
            logger.info(
                "Successfully wrote trade decision for session %s at %s",
                decision.session_id,
                decision.timestamp,
            )
            return
        except (ClientError, Exception) as e:
            last_error = e
            if attempt < MAX_RETRIES:
                backoff = BASE_BACKOFF_SECONDS * (2 ** (attempt - 1))
                logger.warning(
                    "Trade decision write attempt %d/%d failed: %s. Retrying in %ds",
                    attempt,
                    MAX_RETRIES,
                    str(e),
                    backoff,
                    extra={
                        "table_name": table_name,
                        "session_id": decision.session_id,
                        "timestamp": decision.timestamp,
                        "attempt": attempt,
                    },
                )
                time.sleep(backoff)
            else:
                logger.error(
                    "Trade decision write failed after %d retries: %s",
                    MAX_RETRIES,
                    str(last_error),
                    extra={
                        "table_name": table_name,
                        "session_id": decision.session_id,
                        "timestamp": decision.timestamp,
                        "trade_type": decision.trade_type,
                        "symbol": decision.symbol,
                    },
                )
