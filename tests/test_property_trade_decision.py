"""Property-based tests for trade decision record completeness.

**Validates: Requirements 8.1, 8.2, 8.3**

Property 6: Trade decision record completeness
- For any trade decision record, it shall contain all required fields
  (session_id, timestamp, buying_power, reasoning_chain, trade_type,
  symbol, spread_type, long_leg, short_leg, num_contracts, limit_price),
  and reasoning_chain shall not exceed 350KB, and trade_type shall be
  exactly "real" or "shadow".
"""

from decimal import Decimal
from unittest.mock import MagicMock, patch

from hypothesis import given, settings
from hypothesis import strategies as st

from agent.constants import MAX_REASONING_KB
from agent.models import TradeDecision
from agent.persistence import MAX_REASONING_BYTES, write_trade_decision


# --- Strategies for generating random TradeDecision fields ---

session_ids = st.text(
    alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd"), whitelist_characters="-"),
    min_size=1,
    max_size=64,
)

timestamps = st.text(
    alphabet=st.characters(whitelist_categories=("Nd",), whitelist_characters="-T:.Z+"),
    min_size=10,
    max_size=30,
)

buying_powers = st.floats(
    min_value=0.0, max_value=1_000_000.0, allow_nan=False, allow_infinity=False
)

# Generate reasoning chains of various sizes including some that exceed 350KB
# Use a multiplier strategy for oversized chains to avoid slow generation
reasoning_chains = st.one_of(
    st.text(min_size=0, max_size=500),
    st.text(min_size=1000, max_size=5000),
    # Generate oversized reasoning chains by repeating a base string
    st.integers(min_value=MAX_REASONING_BYTES, max_value=MAX_REASONING_BYTES + 10000).map(
        lambda n: "x" * n
    ),
)

trade_types = st.sampled_from(["real", "shadow"])

symbols = st.text(
    alphabet=st.characters(whitelist_categories=("Lu",)),
    min_size=1,
    max_size=10,
)

spread_types = st.sampled_from(["debit", "credit"])

leg_contracts = st.text(
    alphabet=st.characters(whitelist_categories=("Lu", "Nd"), whitelist_characters="_"),
    min_size=5,
    max_size=30,
)

num_contracts_strategy = st.integers(min_value=1, max_value=100)

limit_prices = st.floats(
    min_value=0.01, max_value=999999.99, allow_nan=False, allow_infinity=False
)

# Optional fields
order_ids = st.one_of(st.none(), st.text(min_size=1, max_size=20))
rejection_reasons = st.one_of(st.none(), st.text(min_size=1, max_size=200))


# Required fields that must be present in any written trade decision item
REQUIRED_FIELDS = [
    "session_id",
    "timestamp",
    "buying_power",
    "reasoning_chain",
    "trade_type",
    "symbol",
    "spread_type",
    "long_leg",
    "short_leg",
    "num_contracts",
    "limit_price",
]


class TestPropertyTradeDecisionCompleteness:
    """Property 6: Trade decision record completeness.

    **Validates: Requirements 8.1, 8.2, 8.3**
    """

    @settings(max_examples=100)
    @given(
        session_id=session_ids,
        timestamp=timestamps,
        buying_power=buying_powers,
        reasoning_chain=reasoning_chains,
        trade_type=trade_types,
        symbol=symbols,
        spread_type=spread_types,
        long_leg=leg_contracts,
        short_leg=leg_contracts,
        num_contracts=num_contracts_strategy,
        limit_price=limit_prices,
        order_id=order_ids,
        rejection_reason=rejection_reasons,
    )
    def test_all_required_fields_present(
        self,
        session_id,
        timestamp,
        buying_power,
        reasoning_chain,
        trade_type,
        symbol,
        spread_type,
        long_leg,
        short_leg,
        num_contracts,
        limit_price,
        order_id,
        rejection_reason,
    ):
        """For any random TradeDecision written to DynamoDB, the item
        contains all required fields.
        """
        decision = TradeDecision(
            session_id=session_id,
            timestamp=timestamp,
            buying_power=buying_power,
            reasoning_chain=reasoning_chain,
            trade_type=trade_type,
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
            order_id=order_id,
            rejection_reason=rejection_reason,
        )

        with patch("agent.persistence.boto3") as mock_boto3:
            mock_table = MagicMock()
            mock_boto3.resource.return_value.Table.return_value = mock_table

            write_trade_decision("test-table", decision)

            mock_table.put_item.assert_called_once()
            item = mock_table.put_item.call_args[1]["Item"]

            for field in REQUIRED_FIELDS:
                assert field in item, (
                    f"Required field '{field}' missing from written item. "
                    f"Present keys: {list(item.keys())}"
                )

    @settings(max_examples=100)
    @given(
        session_id=session_ids,
        timestamp=timestamps,
        buying_power=buying_powers,
        reasoning_chain=reasoning_chains,
        trade_type=trade_types,
        symbol=symbols,
        spread_type=spread_types,
        long_leg=leg_contracts,
        short_leg=leg_contracts,
        num_contracts=num_contracts_strategy,
        limit_price=limit_prices,
    )
    def test_reasoning_chain_within_350kb(
        self,
        session_id,
        timestamp,
        buying_power,
        reasoning_chain,
        trade_type,
        symbol,
        spread_type,
        long_leg,
        short_leg,
        num_contracts,
        limit_price,
    ):
        """For any random TradeDecision, reasoning_chain in the written
        item is <= 350KB after truncation.
        """
        decision = TradeDecision(
            session_id=session_id,
            timestamp=timestamp,
            buying_power=buying_power,
            reasoning_chain=reasoning_chain,
            trade_type=trade_type,
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )

        with patch("agent.persistence.boto3") as mock_boto3:
            mock_table = MagicMock()
            mock_boto3.resource.return_value.Table.return_value = mock_table

            write_trade_decision("test-table", decision)

            mock_table.put_item.assert_called_once()
            item = mock_table.put_item.call_args[1]["Item"]

            reasoning_bytes = item["reasoning_chain"].encode("utf-8")
            assert len(reasoning_bytes) <= MAX_REASONING_BYTES, (
                f"reasoning_chain is {len(reasoning_bytes)} bytes, "
                f"exceeds max of {MAX_REASONING_BYTES} bytes ({MAX_REASONING_KB}KB)"
            )

    @settings(max_examples=100)
    @given(
        session_id=session_ids,
        timestamp=timestamps,
        buying_power=buying_powers,
        reasoning_chain=st.text(min_size=0, max_size=200),
        trade_type=trade_types,
        symbol=symbols,
        spread_type=spread_types,
        long_leg=leg_contracts,
        short_leg=leg_contracts,
        num_contracts=num_contracts_strategy,
        limit_price=limit_prices,
    )
    def test_trade_type_is_real_or_shadow(
        self,
        session_id,
        timestamp,
        buying_power,
        reasoning_chain,
        trade_type,
        symbol,
        spread_type,
        long_leg,
        short_leg,
        num_contracts,
        limit_price,
    ):
        """For any random TradeDecision, trade_type in the written item
        is exactly "real" or "shadow".
        """
        decision = TradeDecision(
            session_id=session_id,
            timestamp=timestamp,
            buying_power=buying_power,
            reasoning_chain=reasoning_chain,
            trade_type=trade_type,
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )

        with patch("agent.persistence.boto3") as mock_boto3:
            mock_table = MagicMock()
            mock_boto3.resource.return_value.Table.return_value = mock_table

            write_trade_decision("test-table", decision)

            mock_table.put_item.assert_called_once()
            item = mock_table.put_item.call_args[1]["Item"]

            assert item["trade_type"] in ("real", "shadow"), (
                f"trade_type must be 'real' or 'shadow', got: '{item['trade_type']}'"
            )
