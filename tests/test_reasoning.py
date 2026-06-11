"""Unit tests for agent/reasoning.py helper functions."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent.reasoning import (
    _extract_buying_power_from_messages,
    _extract_snapshots_from_messages,
    _extract_trade_decision_from_messages,
    _parse_observation,
    _parse_trade_from_output,
    run_reasoning_cycle,
)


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


def _make_user_message(content):
    """Create a mock user message."""
    msg = MagicMock()
    msg.type = "human"
    msg.content = content
    return msg


class TestExtractBuyingPowerFromMessages:
    """Tests for _extract_buying_power_from_messages."""

    def test_extracts_from_tool_message_json(self):
        tool_msg = _make_tool_message('{"buying_power": 5000.00}', name="get_account_balances")
        result = {"messages": [tool_msg]}
        assert _extract_buying_power_from_messages(result) == 5000.00

    def test_extracts_from_tool_message_numeric(self):
        tool_msg = _make_tool_message("3500.50", name="get_account_balances")
        result = {"messages": [tool_msg]}
        assert _extract_buying_power_from_messages(result) == 3500.50

    def test_extracts_from_ai_message(self):
        ai_msg = _make_ai_message("The current buying power is $12,500.00")
        result = {"messages": [ai_msg]}
        assert _extract_buying_power_from_messages(result) == 12500.00

    def test_returns_none_for_empty_messages(self):
        result = {"messages": []}
        assert _extract_buying_power_from_messages(result) is None

    def test_returns_none_for_missing_messages(self):
        result = {}
        assert _extract_buying_power_from_messages(result) is None

    def test_prefers_tool_message_over_ai(self):
        tool_msg = _make_tool_message('{"buying_power": 7500.00}', name="get_account_balances")
        ai_msg = _make_ai_message("Buying power is $9000.00")
        result = {"messages": [ai_msg, tool_msg]}
        assert _extract_buying_power_from_messages(result) == 7500.00


class TestExtractSnapshotsFromMessages:
    """Tests for _extract_snapshots_from_messages."""

    def test_extracts_equity_quotes(self):
        data = json.dumps({
            "AAPL": {"bid": 150.0, "ask": 150.5, "last": 150.2},
            "MSFT": {"bid": 380.0, "ask": 380.5, "last": 380.1},
        })
        tool_msg = _make_tool_message(data, name="get_streamed_quotes")
        result = {"messages": [tool_msg]}
        snapshots = _extract_snapshots_from_messages(result)

        assert len(snapshots) == 2
        assert snapshots[0]["symbol"] == "AAPL"
        assert snapshots[0]["record_type"] == "equity"
        assert snapshots[0]["bid"] == 150.0
        assert snapshots[0]["ask"] == 150.5
        assert snapshots[0]["last"] == 150.2

    def test_extracts_option_quotes(self):
        data = json.dumps({
            "AAPL_012025C200": {"bid": 5.0, "ask": 5.5},
        })
        tool_msg = _make_tool_message(data, name="get_streamed_option_quotes")
        result = {"messages": [tool_msg]}
        snapshots = _extract_snapshots_from_messages(result)

        assert len(snapshots) == 1
        assert snapshots[0]["symbol"] == "AAPL_012025C200"
        assert snapshots[0]["record_type"] == "option"
        assert snapshots[0]["bid"] == 5.0
        assert snapshots[0]["ask"] == 5.5

    def test_skips_unavailable_symbols_key(self):
        data = json.dumps({
            "AAPL": {"bid": 150.0, "ask": 150.5, "last": 150.2},
            "unavailable_symbols": ["XYZ"],
        })
        tool_msg = _make_tool_message(data, name="get_streamed_quotes")
        result = {"messages": [tool_msg]}
        snapshots = _extract_snapshots_from_messages(result)

        assert len(snapshots) == 1
        assert snapshots[0]["symbol"] == "AAPL"

    def test_returns_empty_for_no_tool_messages(self):
        ai_msg = _make_ai_message("Some response")
        result = {"messages": [ai_msg]}
        assert _extract_snapshots_from_messages(result) == []


class TestParseObservation:
    """Tests for _parse_observation."""

    def test_returns_dict_as_is(self):
        data = {"key": "value"}
        assert _parse_observation(data) == data

    def test_parses_json_string(self):
        data = '{"key": "value"}'
        assert _parse_observation(data) == {"key": "value"}

    def test_returns_none_for_invalid_json(self):
        assert _parse_observation("not json") is None

    def test_returns_none_for_non_string_non_dict(self):
        assert _parse_observation(42) is None
        assert _parse_observation(None) is None


class TestExtractTradeDecisionFromMessages:
    """Tests for _extract_trade_decision_from_messages."""

    def test_extracts_from_place_order_tool_call(self):
        ai_msg = _make_ai_message(
            "Placing order",
            tool_calls=[{
                "name": "place_order",
                "args": {
                    "symbol": "AAPL",
                    "spread_type": "credit",
                    "long_leg_contract": "AAPL_012025P145",
                    "short_leg_contract": "AAPL_012025P150",
                    "num_contracts": 2,
                    "limit_price": 1.50,
                },
            }],
        )
        tool_msg = _make_tool_message('{"order_id": "ORDER123"}', name="place_order")
        result = {"messages": [ai_msg, tool_msg]}

        decision = _extract_trade_decision_from_messages(
            result, "session-123", "2025-01-15T10:00:00.000Z", 5000.0, "real"
        )

        assert decision is not None
        assert decision.symbol == "AAPL"
        assert decision.spread_type == "credit"
        assert decision.long_leg == "AAPL_012025P145"
        assert decision.short_leg == "AAPL_012025P150"
        assert decision.num_contracts == 2
        assert decision.limit_price == 1.50
        assert decision.order_id == "ORDER123"
        assert decision.trade_type == "real"
        assert decision.session_id == "session-123"

    def test_extracts_rejection_reason(self):
        ai_msg = _make_ai_message(
            "Placing order",
            tool_calls=[{
                "name": "place_order",
                "args": {
                    "symbol": "MSFT",
                    "spread_type": "debit",
                    "long_leg_contract": "MSFT_012025C400",
                    "short_leg_contract": "MSFT_012025C410",
                    "num_contracts": 1,
                    "limit_price": 3.00,
                },
            }],
        )
        tool_msg = _make_tool_message('{"rejection_reason": "Insufficient buying power"}', name="place_order")
        result = {"messages": [ai_msg, tool_msg]}

        decision = _extract_trade_decision_from_messages(
            result, "session-456", "2025-01-15T10:00:00.000Z", 5000.0, "real"
        )

        assert decision is not None
        assert decision.rejection_reason == "Insufficient buying power"
        assert decision.order_id is None

    def test_returns_none_when_no_trade_found(self):
        ai_msg = _make_ai_message("No valid opportunities found.")
        result = {"messages": [ai_msg]}

        decision = _extract_trade_decision_from_messages(
            result, "session-789", "2025-01-15T10:00:00.000Z", 500.0, "shadow"
        )

        assert decision is None

    def test_includes_reasoning_chain(self):
        ai_msg = _make_ai_message(
            "Trade executed successfully",
            tool_calls=[{
                "name": "place_order",
                "args": {
                    "symbol": "AAPL",
                    "spread_type": "debit",
                    "long_leg_contract": "AAPL_012025C150",
                    "short_leg_contract": "AAPL_012025C155",
                    "num_contracts": 1,
                    "limit_price": 2.50,
                },
            }],
        )
        tool_msg = _make_tool_message('{"order_id": "ORD456"}', name="place_order")
        result = {"messages": [ai_msg, tool_msg]}

        decision = _extract_trade_decision_from_messages(
            result, "session-abc", "2025-01-15T10:00:00.000Z", 3000.0, "real"
        )

        assert decision is not None
        assert "place_order" in decision.reasoning_chain


class TestParseTradeFromOutput:
    """Tests for _parse_trade_from_output (shadow trade parsing)."""

    def test_parses_complete_shadow_trade(self):
        output = (
            "I would place a credit spread on AAPL. "
            "Long leg: AAPL_012025P145, Short leg: AAPL_012025P150. "
            "2 contracts at limit_price: $1.50"
        )
        result = _parse_trade_from_output(output)

        assert result is not None
        assert result["symbol"] == "AAPL"
        assert result["spread_type"] == "credit"
        assert result["long_leg"] == "AAPL_012025P145"
        assert result["short_leg"] == "AAPL_012025P150"
        assert result["num_contracts"] == 2
        assert result["limit_price"] == 1.50

    def test_parses_debit_spread(self):
        output = "Recommend debit spread on MSFT, 1 contract"
        result = _parse_trade_from_output(output)

        assert result is not None
        assert result["symbol"] == "MSFT"
        assert result["spread_type"] == "debit"

    def test_returns_none_for_empty_output(self):
        assert _parse_trade_from_output("") is None
        assert _parse_trade_from_output(None) is None

    def test_returns_none_when_no_symbol_or_spread(self):
        output = "No opportunities available at this time."
        assert _parse_trade_from_output(output) is None


class TestRunReasoningCycleSkipConditions:
    """Tests for run_reasoning_cycle skip conditions."""

    @pytest.mark.asyncio
    async def test_skips_when_market_closed(self):
        """Cycle returns None when market is closed."""
        agent = AsyncMock()

        with patch("agent.reasoning.is_market_open", return_value=False):
            result = await run_reasoning_cycle(
                agent, "session-1", "snapshots-table", "decisions-table"
            )

        assert result is None
        agent.ainvoke.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_on_balance_timeout(self):
        """Cycle returns None when get_account_balances times out."""
        agent = AsyncMock()
        agent.ainvoke.side_effect = TimeoutError("MCP timeout")

        with patch("agent.reasoning.is_market_open", return_value=True):
            result = await run_reasoning_cycle(
                agent, "session-1", "snapshots-table", "decisions-table"
            )

        assert result is None

    @pytest.mark.asyncio
    async def test_skips_on_balance_extraction_failure(self):
        """Cycle returns None when buying power can't be extracted."""
        agent = AsyncMock()
        ai_msg = _make_ai_message("Error occurred")
        agent.ainvoke.return_value = {"messages": [ai_msg]}

        with patch("agent.reasoning.is_market_open", return_value=True):
            result = await run_reasoning_cycle(
                agent, "session-1", "snapshots-table", "decisions-table"
            )

        assert result is None

    @pytest.mark.asyncio
    async def test_skips_on_bedrock_error(self):
        """Cycle returns None when Bedrock raises an error."""
        agent = AsyncMock()
        # First call succeeds (balances), second fails (quotes)
        tool_msg = _make_tool_message('{"buying_power": 5000.00}', name="get_account_balances")
        agent.ainvoke.side_effect = [
            {"messages": [tool_msg]},
            Exception("Bedrock throttled"),
        ]

        with patch("agent.reasoning.is_market_open", return_value=True):
            result = await run_reasoning_cycle(
                agent, "session-1", "snapshots-table", "decisions-table"
            )

        assert result is None

    @pytest.mark.asyncio
    async def test_determines_real_trade_type(self):
        """Buying power >= 1000 results in trade_type='real'."""
        agent = AsyncMock()

        # Mock balance response
        tool_msg = _make_tool_message('{"buying_power": 5000.00}', name="get_account_balances")
        balance_response = {"messages": [tool_msg]}
        # Mock quotes response - no tool messages with quote data
        quotes_response = {"messages": [_make_ai_message("Quotes retrieved")]}
        # Mock trade response - no valid opportunity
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
                agent, "session-1", "snapshots-table", "decisions-table"
            )

        # No trade opportunity found, but cycle completed
        assert result is not None
        assert result["trade_type"] == "real"
        assert result["buying_power"] == 5000.00

    @pytest.mark.asyncio
    async def test_determines_shadow_trade_type(self):
        """Buying power < 1000 results in trade_type='shadow'."""
        agent = AsyncMock()

        tool_msg = _make_tool_message('{"buying_power": 500.00}', name="get_account_balances")
        balance_response = {"messages": [tool_msg]}
        quotes_response = {"messages": [_make_ai_message("Quotes retrieved")]}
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
                agent, "session-1", "snapshots-table", "decisions-table"
            )

        assert result is not None
        assert result["trade_type"] == "shadow"
        assert result["buying_power"] == 500.00

    @pytest.mark.asyncio
    async def test_continues_on_snapshot_failure(self):
        """Cycle continues when market snapshot write fails (non-critical)."""
        agent = AsyncMock()

        tool_msg = _make_tool_message('{"buying_power": 5000.00}', name="get_account_balances")
        balance_response = {"messages": [tool_msg]}

        # Quotes with data
        quotes_data = json.dumps({"AAPL": {"bid": 150.0, "ask": 150.5, "last": 150.2}})
        quotes_tool = _make_tool_message(quotes_data, name="get_streamed_quotes")
        quotes_response = {"messages": [quotes_tool]}

        trade_response = {"messages": [_make_ai_message("No valid opportunities found")]}

        agent.ainvoke.side_effect = [
            balance_response,
            quotes_response,
            trade_response,
        ]

        with patch("agent.reasoning.is_market_open", return_value=True), \
             patch("agent.reasoning.write_market_snapshots", side_effect=Exception("DDB error")), \
             patch("agent.reasoning.write_trade_decision"):
            result = await run_reasoning_cycle(
                agent, "session-1", "snapshots-table", "decisions-table"
            )

        # Cycle should still complete despite snapshot failure
        assert result is not None
        assert result["trade_type"] == "real"
