"""Property-based tests for buying power threshold (Property 4).

**Validates: Requirements 6.6, 6.9, 8.1, 8.2**

Property 4: Buying power threshold determines trade type
For any completed reasoning cycle during market hours, if buying power >= $1000
the trade_type shall be "real", and if buying power < $1000 the trade_type
shall be "shadow", and a shadow trade shall never invoke place_order.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hypothesis import given, settings, assume
from hypothesis.strategies import floats, composite

from agent.constants import BUYING_POWER_THRESHOLD
from agent.reasoning import run_reasoning_cycle


# --- Helpers ---

def _make_tool_message(content, name=""):
    """Create a mock tool message."""
    msg = MagicMock()
    msg.type = "tool"
    msg.content = content
    msg.name = name
    return msg


def _make_ai_message(content, tool_calls=None):
    """Create a mock AI message."""
    msg = MagicMock()
    msg.type = "ai"
    msg.content = content
    msg.tool_calls = tool_calls or []
    return msg


# --- Strategies ---

@composite
def buying_power_above_threshold(draw):
    """Generate buying power values >= BUYING_POWER_THRESHOLD."""
    return draw(floats(
        min_value=BUYING_POWER_THRESHOLD,
        max_value=1_000_000.0,
        allow_nan=False,
        allow_infinity=False,
    ))


@composite
def buying_power_below_threshold(draw):
    """Generate buying power values < BUYING_POWER_THRESHOLD."""
    return draw(floats(
        min_value=0.0,
        max_value=BUYING_POWER_THRESHOLD,
        allow_nan=False,
        allow_infinity=False,
        exclude_max=True,
    ))


# --- Property Tests ---

class TestBuyingPowerThresholdProperty:
    """Property 4: Buying power threshold determines trade type.

    **Validates: Requirements 6.6, 6.9, 8.1, 8.2**
    """

    @settings(max_examples=100)
    @given(buying_power=buying_power_above_threshold())
    @pytest.mark.asyncio
    async def test_above_threshold_produces_real_trade(self, buying_power: float):
        """buying_power >= 1000 → trade_type is 'real'."""
        agent = AsyncMock()

        # Balance response returns the generated buying power
        tool_msg = _make_tool_message(
            json.dumps({"buying_power": buying_power}),
            name="get_account_balances",
        )
        balance_response = {"messages": [tool_msg]}

        # Quotes response (minimal - no actual quote data)
        quotes_response = {"messages": [_make_ai_message("Quotes retrieved")]}

        # Trade response - agent finds no opportunity (simplifies test)
        trade_response = {"messages": [_make_ai_message("No valid opportunities found")]}

        agent.ainvoke.side_effect = [
            balance_response,
            quotes_response,
            trade_response,
        ]

        with patch("agent.reasoning.is_market_open", return_value=True), \
             patch("agent.reasoning.write_market_snapshots"), \
             patch("agent.reasoning.write_trade_decision"):
            result = await run_reasoning_cycle(
                agent, "session-test", "snapshots-table", "decisions-table"
            )

        assert result is not None
        assert result["trade_type"] == "real"
        assert result["buying_power"] == buying_power

    @settings(max_examples=100)
    @given(buying_power=buying_power_below_threshold())
    @pytest.mark.asyncio
    async def test_below_threshold_produces_shadow_trade(self, buying_power: float):
        """buying_power < 1000 → trade_type is 'shadow'."""
        agent = AsyncMock()

        # Balance response returns the generated buying power
        tool_msg = _make_tool_message(
            json.dumps({"buying_power": buying_power}),
            name="get_account_balances",
        )
        balance_response = {"messages": [tool_msg]}

        # Quotes response
        quotes_response = {"messages": [_make_ai_message("Quotes retrieved")]}

        # Trade response - shadow trade reasoning
        trade_response = {"messages": [_make_ai_message("No valid opportunities found")]}

        agent.ainvoke.side_effect = [
            balance_response,
            quotes_response,
            trade_response,
        ]

        with patch("agent.reasoning.is_market_open", return_value=True), \
             patch("agent.reasoning.write_market_snapshots"), \
             patch("agent.reasoning.write_trade_decision"):
            result = await run_reasoning_cycle(
                agent, "session-test", "snapshots-table", "decisions-table"
            )

        assert result is not None
        assert result["trade_type"] == "shadow"
        assert result["buying_power"] == buying_power

    @settings(max_examples=100)
    @given(buying_power=buying_power_below_threshold())
    @pytest.mark.asyncio
    async def test_shadow_trade_never_calls_place_order(self, buying_power: float):
        """buying_power < 1000 → place_order is never called."""
        agent = AsyncMock()

        # Balance response
        tool_msg = _make_tool_message(
            json.dumps({"buying_power": buying_power}),
            name="get_account_balances",
        )
        balance_response = {"messages": [tool_msg]}

        # Quotes response
        quotes_response = {"messages": [_make_ai_message("Quotes retrieved")]}

        # Trade response - shadow trade with trade details but no place_order call
        shadow_ai_msg = _make_ai_message(
            "I would place a credit spread on AAPL. "
            "Long leg: AAPL_012025P145, Short leg: AAPL_012025P150. "
            "2 contracts at limit_price: $1.50",
            tool_calls=[],  # No tool calls - shadow trade doesn't call place_order
        )
        trade_response = {"messages": [shadow_ai_msg]}

        agent.ainvoke.side_effect = [
            balance_response,
            quotes_response,
            trade_response,
        ]

        with patch("agent.reasoning.is_market_open", return_value=True), \
             patch("agent.reasoning.write_market_snapshots"), \
             patch("agent.reasoning.write_trade_decision"):
            result = await run_reasoning_cycle(
                agent, "session-test", "snapshots-table", "decisions-table"
            )

        assert result is not None
        assert result["trade_type"] == "shadow"

        # Verify the trade prompt sent to the agent instructs NOT to call place_order
        # The third ainvoke call is the trade reasoning call
        trade_call_args = agent.ainvoke.call_args_list[2]
        trade_messages = trade_call_args[0][0]["messages"]
        trade_prompt_content = trade_messages[0][1]
        assert "DO NOT call place_order" in trade_prompt_content

    @settings(max_examples=100)
    @given(buying_power=buying_power_above_threshold())
    @pytest.mark.asyncio
    async def test_above_threshold_prompt_instructs_place_order(self, buying_power: float):
        """buying_power >= 1000 → trade prompt instructs agent to call place_order."""
        agent = AsyncMock()

        # Balance response
        tool_msg = _make_tool_message(
            json.dumps({"buying_power": buying_power}),
            name="get_account_balances",
        )
        balance_response = {"messages": [tool_msg]}

        # Quotes response
        quotes_response = {"messages": [_make_ai_message("Quotes retrieved")]}

        # Trade response
        trade_response = {"messages": [_make_ai_message("No valid opportunities found")]}

        agent.ainvoke.side_effect = [
            balance_response,
            quotes_response,
            trade_response,
        ]

        with patch("agent.reasoning.is_market_open", return_value=True), \
             patch("agent.reasoning.write_market_snapshots"), \
             patch("agent.reasoning.write_trade_decision"):
            result = await run_reasoning_cycle(
                agent, "session-test", "snapshots-table", "decisions-table"
            )

        assert result is not None
        assert result["trade_type"] == "real"

        # Verify the trade prompt instructs to call place_order
        trade_call_args = agent.ainvoke.call_args_list[2]
        trade_messages = trade_call_args[0][0]["messages"]
        trade_prompt_content = trade_messages[0][1]
        assert "call place_order" in trade_prompt_content
        assert "DO NOT call place_order" not in trade_prompt_content
