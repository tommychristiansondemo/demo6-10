"""LangChain ReAct agent setup and reasoning cycle orchestration.

Connects to the MCP server over SSE, loads trading tools, and runs
reasoning cycles that evaluate market data and make trade decisions.
"""

import asyncio
import json
import logging
from datetime import datetime, timezone

from langchain_aws import ChatBedrock
from langgraph.prebuilt import create_react_agent
from langchain_mcp_adapters.client import MultiServerMCPClient

from agent.constants import BUYING_POWER_THRESHOLD
from agent.market_hours import is_market_open
from agent.models import TradeDecision
from agent.persistence import write_market_snapshots, write_trade_decision

logger = logging.getLogger(__name__)

# Bedrock model configuration
MODEL_ID = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
REGION = "us-east-1"

# System prompt for the ReAct agent
SYSTEM_PROMPT = (
    "You are an algorithmic trading agent that evaluates vertical spread option trades.\n\n"
    "Your job is to:\n"
    "1. Analyze the market data (equity quotes and option quotes) provided\n"
    "2. Evaluate potential vertical spread opportunities (debit or credit spreads)\n"
    "3. Consider spread width, premium, and probability of profit based on bid/ask prices\n"
    "4. Select the best opportunity if one exists\n"
    "5. Determine the limit order price within the bid/ask spread\n"
    "6. Determine the number of contracts such that total risk does not exceed available buying power\n\n"
    "Trading rules:\n"
    "- Only execute defined-risk trades: vertical debit spreads or vertical credit spreads\n"
    "- For a debit spread: you pay premium (max loss = premium paid)\n"
    "- For a credit spread: you receive premium (max loss = spread width - premium received)\n"
    "- Place limit orders within the natural bid/ask spread of the vertical spread\n\n"
    "If buying power is sufficient (>= $100), place a real order using place_order.\n"
    "If buying power is insufficient (< $100), reason through what trade you would have placed "
    "but DO NOT call place_order.\n\n"
    "Respond with your analysis and trade decision."
)


async def create_agent(mcp_url: str) -> tuple:
    """Create a ReAct agent connected to the MCP server over SSE.

    Connects MultiServerMCPClient to the MCP server, loads available tools,
    creates a ChatBedrock LLM with Claude Sonnet 4.5, and builds a ReAct agent.

    Args:
        mcp_url: The MCP server SSE endpoint URL (e.g., http://host:8000/sse).

    Returns:
        A tuple of (CompiledStateGraph agent, MultiServerMCPClient). The client
        must be kept alive for the agent to function.
    """
    logger.info(
        json.dumps({
            "event": "agent_creation_start",
            "mcp_url": mcp_url,
            "model_id": MODEL_ID,
        })
    )

    client = MultiServerMCPClient(
        {"trading": {"url": mcp_url, "transport": "sse"}}
    )

    tools = await client.get_tools()

    llm = ChatBedrock(
        model_id=MODEL_ID,
        region_name=REGION,
    )

    agent = create_react_agent(llm, tools, prompt=SYSTEM_PROMPT)

    logger.info(
        json.dumps({
            "event": "agent_creation_success",
            "tools_loaded": len(tools),
            "tool_names": [t.name for t in tools],
        })
    )

    return agent, client


async def run_reasoning_cycle(
    agent,
    session_id: str,
    snapshots_table: str,
    decisions_table: str,
) -> dict | None:
    """Orchestrate a single reasoning cycle.

    Sequence: check market hours → get balances → get quotes →
    write snapshots → reason → place order or shadow → write decision.

    Returns early (None) on: market closed, get_account_balances failure,
    MCP tool timeout, or Bedrock error.

    Args:
        agent: The configured langgraph CompiledStateGraph agent.
        session_id: UUID session identifier for this agent run.
        snapshots_table: DynamoDB table name for market snapshots.
        decisions_table: DynamoDB table name for trade decisions.

    Returns:
        A dict with cycle results on success, or None if the cycle was skipped.
    """
    cycle_timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    # Step 1: Check market hours
    if not is_market_open():
        logger.info(
            json.dumps({
                "event": "cycle_skipped",
                "reason": "market_closed",
                "session_id": session_id,
                "timestamp": cycle_timestamp,
            })
        )
        return None

    # Step 2: Get account balances
    try:
        balance_result = await agent.ainvoke(
            {"messages": [("user", "Call get_account_balances to retrieve the current option buying power. Return only the numeric buying power value.")]}
        )
        buying_power = _extract_buying_power_from_messages(balance_result)
        if buying_power is None:
            logger.error(
                json.dumps({
                    "event": "cycle_skipped",
                    "reason": "get_account_balances_failure",
                    "session_id": session_id,
                    "timestamp": cycle_timestamp,
                })
            )
            return None
    except (TimeoutError, asyncio.TimeoutError) as e:
        logger.error(
            json.dumps({
                "event": "cycle_skipped",
                "reason": "mcp_tool_timeout",
                "session_id": session_id,
                "timestamp": cycle_timestamp,
                "error": str(e),
            })
        )
        return None
    except Exception as e:
        logger.error(
            json.dumps({
                "event": "cycle_skipped",
                "reason": "get_account_balances_failure",
                "session_id": session_id,
                "timestamp": cycle_timestamp,
                "error": str(e),
            })
        )
        return None

    logger.info(
        json.dumps({
            "event": "buying_power_retrieved",
            "session_id": session_id,
            "buying_power": buying_power,
        })
    )

    # Step 3: Get quotes (equity and option)
    try:
        quotes_result = await agent.ainvoke(
            {"messages": [("user", "Call get_streamed_quotes for all watchlist symbols and get_streamed_option_quotes for all option contracts. Return the full quote data.")]}
        )
    except (TimeoutError, asyncio.TimeoutError) as e:
        logger.error(
            json.dumps({
                "event": "cycle_skipped",
                "reason": "mcp_tool_timeout",
                "session_id": session_id,
                "timestamp": cycle_timestamp,
                "error": str(e),
            })
        )
        return None
    except Exception as e:
        logger.error(
            json.dumps({
                "event": "cycle_skipped",
                "reason": "bedrock_error",
                "session_id": session_id,
                "timestamp": cycle_timestamp,
                "error": str(e),
            })
        )
        return None

    # Step 4: Write market snapshots (non-critical)
    snapshots = _extract_snapshots_from_messages(quotes_result)
    if snapshots:
        try:
            write_market_snapshots(snapshots_table, snapshots, cycle_timestamp)
        except Exception as e:
            logger.error(
                json.dumps({
                    "event": "snapshot_write_failed",
                    "session_id": session_id,
                    "timestamp": cycle_timestamp,
                    "error": str(e),
                })
            )
            # Non-critical - continue cycle

    # Step 5: Reason about trade and execute or shadow
    trade_type = "real" if buying_power >= BUYING_POWER_THRESHOLD else "shadow"

    try:
        if trade_type == "real":
            trade_prompt = (
                f"Based on the market data, evaluate all possible vertical spread opportunities. "
                f"Current buying power is ${buying_power:.2f}. "
                f"Select the best vertical spread trade (debit or credit). "
                f"Determine the limit price within the bid/ask spread and the number of contracts "
                f"such that total risk does not exceed ${buying_power:.2f}. "
                f"Then call place_order with the selected parameters. "
                f"Report the symbol, spread_type, long_leg, short_leg, num_contracts, limit_price, "
                f"and the order result."
            )
        else:
            trade_prompt = (
                f"Based on the market data, evaluate all possible vertical spread opportunities. "
                f"Current buying power is ${buying_power:.2f} which is below the $100 threshold. "
                f"This is a SHADOW trade - DO NOT call place_order. "
                f"Reason through what trade you would have placed: determine the symbol, spread_type "
                f"(debit or credit), long_leg contract, short_leg contract, limit_price, and "
                f"num_contracts. Report all these details."
            )

        trade_result = await agent.ainvoke({"messages": [("user", trade_prompt)]})

    except (TimeoutError, asyncio.TimeoutError) as e:
        logger.error(
            json.dumps({
                "event": "cycle_skipped",
                "reason": "mcp_tool_timeout",
                "session_id": session_id,
                "timestamp": cycle_timestamp,
                "error": str(e),
            })
        )
        return None
    except Exception as e:
        logger.error(
            json.dumps({
                "event": "cycle_skipped",
                "reason": "bedrock_error",
                "session_id": session_id,
                "timestamp": cycle_timestamp,
                "error": str(e),
            })
        )
        return None

    # Step 6: Extract trade decision and write to DynamoDB
    decision = _extract_trade_decision_from_messages(
        trade_result, session_id, cycle_timestamp, buying_power, trade_type
    )

    if decision:
        write_trade_decision(decisions_table, decision)
        logger.info(
            json.dumps({
                "event": "trade_decision_written",
                "session_id": session_id,
                "timestamp": cycle_timestamp,
                "trade_type": trade_type,
                "symbol": decision.symbol,
                "spread_type": decision.spread_type,
            })
        )
    else:
        logger.info(
            json.dumps({
                "event": "no_trade_opportunity",
                "session_id": session_id,
                "timestamp": cycle_timestamp,
                "trade_type": trade_type,
            })
        )

    return {
        "session_id": session_id,
        "timestamp": cycle_timestamp,
        "trade_type": trade_type,
        "buying_power": buying_power,
        "decision": decision,
    }


def _extract_buying_power_from_messages(result: dict) -> float | None:
    """Extract numeric buying power from langgraph agent result.

    The langgraph agent returns {"messages": [...]}, where messages
    include AIMessage, ToolMessage, etc.

    Args:
        result: The agent result dict with messages list.

    Returns:
        The buying power as a float, or None if extraction failed.
    """
    import re

    messages = result.get("messages", [])
    if not messages:
        return None

    # Check tool messages first (most reliable)
    for msg in messages:
        if hasattr(msg, "type") and msg.type == "tool":
            content = msg.content if isinstance(msg.content, str) else str(msg.content)
            # Try parsing as JSON
            try:
                data = json.loads(content)
                if isinstance(data, dict):
                    bp = data.get("buying_power") or data.get("option_buying_power")
                    if bp is not None:
                        return float(bp)
            except (json.JSONDecodeError, ValueError, TypeError):
                pass
            # Try regex on tool response
            matches = re.findall(r'[\d,]+\.?\d*', content)
            for match in matches:
                try:
                    value = float(match.replace(",", ""))
                    if value >= 0:
                        return value
                except ValueError:
                    continue

    # Check AI messages (final answer)
    for msg in reversed(messages):
        if hasattr(msg, "type") and msg.type == "ai":
            content = msg.content if isinstance(msg.content, str) else str(msg.content)
            if not content:
                continue
            matches = re.findall(r'\$?([\d,]+\.?\d*)', content)
            for match in matches:
                try:
                    value = float(match.replace(",", ""))
                    if value >= 0:
                        return value
                except ValueError:
                    continue

    return None


def _extract_snapshots_from_messages(result: dict) -> list[dict]:
    """Extract market snapshot data from langgraph agent result.

    Parses tool messages to find quote data from get_streamed_quotes
    and get_streamed_option_quotes tool calls.

    Args:
        result: The agent result dict with messages list.

    Returns:
        A list of snapshot dicts suitable for write_market_snapshots.
    """
    snapshots = []
    messages = result.get("messages", [])

    for msg in messages:
        if not hasattr(msg, "type") or msg.type != "tool":
            continue

        content = msg.content if isinstance(msg.content, str) else str(msg.content)
        tool_name = getattr(msg, "name", "") or ""

        # Parse the tool response
        parsed = _parse_observation(content)
        if not isinstance(parsed, dict):
            continue

        if tool_name == "get_streamed_quotes":
            for symbol, data in parsed.items():
                if symbol == "unavailable_symbols":
                    continue
                if isinstance(data, dict):
                    snapshot = {
                        "symbol": symbol,
                        "record_type": "equity",
                        "bid": data.get("bid", 0),
                        "ask": data.get("ask", 0),
                        "last": data.get("last"),
                    }
                    snapshots.append(snapshot)

        elif tool_name == "get_streamed_option_quotes":
            for contract, data in parsed.items():
                if contract == "unavailable_symbols":
                    continue
                if isinstance(data, dict):
                    snapshot = {
                        "symbol": contract,
                        "record_type": "option",
                        "bid": data.get("bid", 0),
                        "ask": data.get("ask", 0),
                    }
                    snapshots.append(snapshot)

    return snapshots


def _extract_trade_decision_from_messages(
    result: dict,
    session_id: str,
    timestamp: str,
    buying_power: float,
    trade_type: str,
) -> TradeDecision | None:
    """Extract trade decision details from langgraph agent result.

    Parses message history to build a TradeDecision.

    Args:
        result: The agent result dict with messages list.
        session_id: The current session UUID.
        timestamp: ISO 8601 cycle timestamp.
        buying_power: Current account buying power.
        trade_type: "real" or "shadow".

    Returns:
        A TradeDecision instance, or None if no trade opportunity was found.
    """
    messages = result.get("messages", [])

    # Build reasoning chain from all messages
    reasoning_parts = []
    order_id = None
    rejection_reason = None
    symbol = ""
    spread_type = ""
    long_leg = ""
    short_leg = ""
    num_contracts = 0
    limit_price = 0.0

    for msg in messages:
        if not hasattr(msg, "type"):
            continue

        if msg.type == "ai":
            content = msg.content if isinstance(msg.content, str) else str(msg.content)
            if content:
                reasoning_parts.append(f"AI: {content[:5000]}")

            # Check for tool calls in AI message
            tool_calls = getattr(msg, "tool_calls", None) or []
            for tc in tool_calls:
                tool_name = tc.get("name", "")
                tool_args = tc.get("args", {})
                reasoning_parts.append(f"Tool call: {tool_name}({tool_args})")

                if tool_name == "place_order":
                    symbol = tool_args.get("symbol", "")
                    spread_type = tool_args.get("spread_type", "")
                    long_leg = tool_args.get("long_leg_contract", tool_args.get("long_leg", ""))
                    short_leg = tool_args.get("short_leg_contract", tool_args.get("short_leg", ""))
                    num_contracts = int(tool_args.get("num_contracts", 0))
                    limit_price = float(tool_args.get("limit_price", 0.0))

        elif msg.type == "tool":
            content = msg.content if isinstance(msg.content, str) else str(msg.content)
            tool_name = getattr(msg, "name", "") or ""
            reasoning_parts.append(f"Tool result ({tool_name}): {content[:5000]}")

            # Extract order result from place_order response
            if tool_name == "place_order":
                obs = _parse_observation(content)
                if isinstance(obs, dict):
                    order_id = obs.get("order_id")
                    rejection_reason = obs.get("rejection_reason")

    reasoning_chain = "\n".join(reasoning_parts)

    # If no place_order was found (shadow trades), try to parse from AI output
    if not symbol:
        # Get the last AI message content
        last_ai_content = ""
        for msg in reversed(messages):
            if hasattr(msg, "type") and msg.type == "ai":
                last_ai_content = msg.content if isinstance(msg.content, str) else str(msg.content)
                if last_ai_content:
                    break

        extracted = _parse_trade_from_output(last_ai_content)
        if extracted:
            symbol = extracted.get("symbol", "")
            spread_type = extracted.get("spread_type", "")
            long_leg = extracted.get("long_leg", "")
            short_leg = extracted.get("short_leg", "")
            num_contracts = int(extracted.get("num_contracts", 0))
            limit_price = float(extracted.get("limit_price", 0.0))

    # If we still don't have a symbol, no trade opportunity was found
    if not symbol:
        return None

    return TradeDecision(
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


def _parse_observation(observation) -> dict | None:
    """Parse an observation into a dict, handling string JSON or dict types."""
    if isinstance(observation, dict):
        return observation
    if isinstance(observation, str):
        try:
            return json.loads(observation)
        except (json.JSONDecodeError, ValueError):
            return None
    return None


def _parse_trade_from_output(output: str) -> dict | None:
    """Attempt to parse trade details from agent's text output.

    Used for shadow trades where place_order is not called.
    Looks for common patterns in the agent's reasoning output.

    Args:
        output: The agent's final text output.

    Returns:
        A dict with trade parameters, or None if parsing failed.
    """
    import re

    if not output:
        return None

    result = {}

    # Try to find symbol (uppercase 2-5 chars, must be surrounded by word boundaries)
    symbol_match = re.search(r'\b([A-Z]{2,5})\b', output)
    if symbol_match:
        result["symbol"] = symbol_match.group(1)

    # Try to find spread_type
    if "debit" in output.lower():
        result["spread_type"] = "debit"
    elif "credit" in output.lower():
        result["spread_type"] = "credit"

    # Try to find contract symbols (format like AAPL_012025C200)
    contract_matches = re.findall(r'[A-Z]{1,5}_?\d{6}[CP]\d+(?:\.\d+)?', output)
    if len(contract_matches) >= 2:
        result["long_leg"] = contract_matches[0]
        result["short_leg"] = contract_matches[1]
    elif len(contract_matches) == 1:
        result["long_leg"] = contract_matches[0]
        result["short_leg"] = ""

    # Try to find num_contracts
    contracts_match = re.search(r'(\d+)\s*contract', output.lower())
    if contracts_match:
        result["num_contracts"] = int(contracts_match.group(1))

    # Try to find limit_price
    price_match = re.search(r'limit[_\s]*price[:\s]*\$?([\d.]+)', output.lower())
    if price_match:
        result["limit_price"] = float(price_match.group(1))
    else:
        price_match = re.search(r'\$?([\d]+\.\d{2})\s*(?:per|limit)', output.lower())
        if price_match:
            result["limit_price"] = float(price_match.group(1))

    # Only return if we have at least symbol and spread_type
    if "symbol" in result and "spread_type" in result:
        result.setdefault("long_leg", "")
        result.setdefault("short_leg", "")
        result.setdefault("num_contracts", 1)
        result.setdefault("limit_price", 0.0)
        return result

    return None
