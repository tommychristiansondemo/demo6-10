"""Agent entry point for the algorithmic trading demo.

Configures structured JSON logging, generates a session ID, discovers
the MCP server via Cloud Map, and enters an infinite reasoning cycle
loop with configurable intervals. Handles graceful shutdown on
SIGINT/SIGTERM.
"""

import asyncio
import json
import logging
import os
import signal
import sys
import time
import uuid

from agent.constants import CYCLE_INTERVAL
from agent.discovery import discover_mcp_endpoint
from agent.reasoning import create_agent, run_reasoning_cycle

# Module-level shutdown event for signal handling
_shutdown_event: asyncio.Event | None = None


def configure_logging() -> None:
    """Configure structured JSON logging to stdout for CloudWatch.

    Sets up the root logger with a JSON formatter that outputs
    structured log records compatible with CloudWatch Logs Insights.
    """

    class JsonFormatter(logging.Formatter):
        """Format log records as JSON objects."""

        def format(self, record: logging.LogRecord) -> str:
            from datetime import datetime, timezone

            dt = datetime.fromtimestamp(record.created, tz=timezone.utc)
            timestamp = dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(dt.microsecond / 1000):03d}Z"

            log_entry = {
                "timestamp": timestamp,
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
            }
            if record.exc_info and record.exc_info[0] is not None:
                log_entry["exception"] = self.formatException(record.exc_info)
            return json.dumps(log_entry)

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    # Remove any existing handlers to avoid duplicate output
    root_logger.handlers.clear()
    root_logger.addHandler(handler)


def _handle_shutdown_signal(signum: int, frame) -> None:
    """Handle SIGINT/SIGTERM for graceful shutdown.

    Sets the shutdown event so the main loop can exit cleanly
    after completing or aborting the current cycle.
    """
    global _shutdown_event
    logger = logging.getLogger(__name__)
    sig_name = signal.Signals(signum).name
    logger.info(
        json.dumps({
            "event": "shutdown_signal_received",
            "signal": sig_name,
        })
    )
    if _shutdown_event is not None:
        _shutdown_event.set()


async def _interruptible_sleep(seconds: float, shutdown_event: asyncio.Event) -> bool:
    """Sleep for the specified duration, but return early if shutdown is requested.

    Args:
        seconds: Number of seconds to sleep.
        shutdown_event: Event that signals shutdown.

    Returns:
        True if shutdown was requested during sleep, False if sleep completed normally.
    """
    try:
        await asyncio.wait_for(shutdown_event.wait(), timeout=seconds)
        return True  # Shutdown was requested
    except asyncio.TimeoutError:
        return False  # Sleep completed normally


async def main() -> None:
    """Run the agent's main loop.

    Startup sequence:
    1. Configure structured JSON logging to stdout
    2. Register signal handlers for graceful shutdown
    3. Generate session_id (UUID)
    4. Read configuration from environment variables
    5. Discover MCP endpoint via Cloud Map
    6. Create agent (connect MCP, load tools, init LLM)
    7. Initial delay (configurable via LOOP_INTERVAL)
    8. Enter infinite loop: run_reasoning_cycle -> sleep
    9. On any cycle exception: log error, continue to next cycle
    10. On shutdown signal: exit cleanly
    """
    global _shutdown_event

    # Step 1: Configure logging
    configure_logging()
    logger = logging.getLogger(__name__)

    # Step 2: Register signal handlers for graceful shutdown
    _shutdown_event = asyncio.Event()
    signal.signal(signal.SIGINT, _handle_shutdown_signal)
    signal.signal(signal.SIGTERM, _handle_shutdown_signal)

    # Step 3: Generate session ID
    session_id = str(uuid.uuid4())
    logger.info(
        json.dumps({
            "event": "agent_startup",
            "session_id": session_id,
        })
    )

    # Step 4: Read environment variables
    snapshots_table = os.environ.get("DYNAMODB_SNAPSHOTS_TABLE", "market_snapshots")
    decisions_table = os.environ.get("DYNAMODB_DECISIONS_TABLE", "trade_decisions")
    namespace = os.environ.get("CLOUDMAP_NAMESPACE", "trading.local")
    service_name = os.environ.get("MCP_SERVICE_NAME", "mcp-server")
    loop_interval = int(os.environ.get("LOOP_INTERVAL", str(CYCLE_INTERVAL)))

    logger.info(
        json.dumps({
            "event": "configuration_loaded",
            "session_id": session_id,
            "snapshots_table": snapshots_table,
            "decisions_table": decisions_table,
            "cloudmap_namespace": namespace,
            "mcp_service_name": service_name,
            "loop_interval": loop_interval,
            "region": os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
        })
    )

    # Step 5: Discover MCP endpoint via Cloud Map
    mcp_url = discover_mcp_endpoint(namespace=namespace, service=service_name)
    logger.info(
        json.dumps({
            "event": "mcp_endpoint_discovered",
            "session_id": session_id,
            "mcp_url": mcp_url,
        })
    )

    # Step 6: Create agent (connect MCP, load tools, init LLM)
    agent, client = await create_agent(mcp_url)
    logger.info(
        json.dumps({
            "event": "agent_ready",
            "session_id": session_id,
        })
    )

    # Step 7: Initial delay before first cycle
    logger.info(
        json.dumps({
            "event": "initial_delay_start",
            "session_id": session_id,
            "delay_seconds": loop_interval,
        })
    )
    shutdown_requested = await _interruptible_sleep(loop_interval, _shutdown_event)
    if shutdown_requested:
        logger.info(
            json.dumps({
                "event": "agent_shutdown",
                "session_id": session_id,
                "reason": "shutdown_during_initial_delay",
            })
        )
        return

    # Step 8: Enter infinite loop
    cycle_count = 0
    while not _shutdown_event.is_set():
        cycle_count += 1
        cycle_start = time.monotonic()

        logger.info(
            json.dumps({
                "event": "cycle_start",
                "session_id": session_id,
                "cycle_number": cycle_count,
            })
        )

        try:
            # Step 9: Run reasoning cycle; on error, log and continue
            result = await run_reasoning_cycle(
                agent, session_id, snapshots_table, decisions_table
            )

            cycle_duration = time.monotonic() - cycle_start
            logger.info(
                json.dumps({
                    "event": "cycle_complete",
                    "session_id": session_id,
                    "cycle_number": cycle_count,
                    "duration_seconds": round(cycle_duration, 2),
                    "result": "executed" if result else "skipped",
                })
            )

        except Exception as e:
            cycle_duration = time.monotonic() - cycle_start
            logger.error(
                json.dumps({
                    "event": "cycle_error",
                    "session_id": session_id,
                    "cycle_number": cycle_count,
                    "duration_seconds": round(cycle_duration, 2),
                    "error": str(e),
                    "error_type": type(e).__name__,
                })
            )

        # Sleep until next cycle (interruptible by shutdown signal)
        shutdown_requested = await _interruptible_sleep(loop_interval, _shutdown_event)
        if shutdown_requested:
            break

    # Step 10: Graceful shutdown
    logger.info(
        json.dumps({
            "event": "agent_shutdown",
            "session_id": session_id,
            "cycles_completed": cycle_count,
            "reason": "signal_received",
        })
    )

    # Clean up the MCP client connection
    try:
        if hasattr(client, 'close'):
            await client.close()
        elif hasattr(client, '__aexit__'):
            await client.__aexit__(None, None, None)
        logger.info(
            json.dumps({
                "event": "mcp_client_closed",
                "session_id": session_id,
            })
        )
    except Exception as e:
        logger.warning(
            json.dumps({
                "event": "mcp_client_close_error",
                "session_id": session_id,
                "error": str(e),
            })
        )


if __name__ == "__main__":
    asyncio.run(main())
