"""Unit tests for agent/main.py entry point."""

import asyncio
import json
import logging
import os
import signal
import sys
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, ".")
from agent.main import (
    _handle_shutdown_signal,
    _interruptible_sleep,
    _shutdown_event,
    configure_logging,
    main,
)


class TestConfigureLogging:
    """Tests for structured JSON logging configuration."""

    def test_configure_logging_sets_json_handler(self, capsys):
        """Logging produces valid JSON output to stdout."""
        configure_logging()
        logger = logging.getLogger("test_json")
        logger.info("hello")

        captured = capsys.readouterr()
        record = json.loads(captured.out.strip())
        assert record["level"] == "INFO"
        assert record["message"] == "hello"
        assert record["logger"] == "test_json"
        assert "timestamp" in record

    def test_configure_logging_timestamp_format(self, capsys):
        """Timestamp uses ISO 8601 with millisecond precision."""
        configure_logging()
        logger = logging.getLogger("test_ts")
        logger.info("ts_test")

        captured = capsys.readouterr()
        record = json.loads(captured.out.strip())
        ts = record["timestamp"]
        # Format: YYYY-MM-DDTHH:MM:SS.mmmZ
        assert ts.endswith("Z")
        assert "T" in ts
        # Millisecond part after the dot should be 3 digits
        parts = ts.split(".")
        assert len(parts) == 2
        assert len(parts[1]) == 4  # "mmmZ"

    def test_configure_logging_includes_exception(self, capsys):
        """Exception info is included in JSON output."""
        configure_logging()
        logger = logging.getLogger("test_exc")
        try:
            raise ValueError("test error")
        except ValueError:
            logger.error("oops", exc_info=True)

        captured = capsys.readouterr()
        record = json.loads(captured.out.strip())
        assert record["level"] == "ERROR"
        assert "exception" in record
        assert "ValueError" in record["exception"]

    def test_configure_logging_clears_existing_handlers(self):
        """Calling configure_logging clears prior handlers."""
        root = logging.getLogger()
        root.addHandler(logging.StreamHandler())
        initial_count = len(root.handlers)

        configure_logging()

        # Should have exactly 1 handler after reconfiguration
        assert len(root.handlers) == 1


class TestInterruptibleSleep:
    """Tests for the _interruptible_sleep helper."""

    @pytest.mark.asyncio
    async def test_sleep_completes_normally(self):
        """Returns False when sleep completes without shutdown signal."""
        event = asyncio.Event()
        result = await _interruptible_sleep(0.01, event)
        assert result is False

    @pytest.mark.asyncio
    async def test_sleep_interrupted_by_shutdown(self):
        """Returns True when shutdown event is set during sleep."""
        event = asyncio.Event()

        async def set_event():
            await asyncio.sleep(0.01)
            event.set()

        asyncio.create_task(set_event())
        result = await _interruptible_sleep(10.0, event)
        assert result is True


class TestHandleShutdownSignal:
    """Tests for signal handling."""

    def test_signal_handler_sets_event(self):
        """The signal handler sets the shutdown event."""
        import agent.main

        event = asyncio.Event()
        agent.main._shutdown_event = event

        _handle_shutdown_signal(signal.SIGTERM, None)

        assert event.is_set()

        # Clean up
        agent.main._shutdown_event = None

    def test_signal_handler_does_nothing_if_no_event(self):
        """Signal handler is safe to call when event is None."""
        import agent.main

        agent.main._shutdown_event = None
        # Should not raise
        _handle_shutdown_signal(signal.SIGINT, None)


class TestMainFunction:
    """Tests for the main async entry point."""

    @pytest.mark.asyncio
    async def test_main_generates_uuid_session_id(self, capsys):
        """Session ID is a valid UUID generated at startup."""
        test_uuid = uuid.UUID("12345678-1234-5678-1234-567812345678")

        with patch("agent.main.discover_mcp_endpoint") as mock_discover, \
             patch("agent.main.create_agent") as mock_create, \
             patch("agent.main.run_reasoning_cycle") as mock_cycle, \
             patch("agent.main._interruptible_sleep") as mock_sleep, \
             patch("agent.main.uuid.uuid4") as mock_uuid:

            mock_uuid.return_value = test_uuid
            mock_discover.return_value = "http://1.2.3.4:8000/sse"
            mock_create.return_value = (MagicMock(), MagicMock())
            mock_cycle.return_value = None
            # First sleep (initial delay) completes, second signals shutdown
            mock_sleep.side_effect = [False, True]

            await main()

            mock_uuid.assert_called_once()

    @pytest.mark.asyncio
    async def test_main_discovers_mcp_endpoint(self):
        """Main calls discover_mcp_endpoint with correct namespace/service."""
        with patch("agent.main.discover_mcp_endpoint") as mock_discover, \
             patch("agent.main.create_agent") as mock_create, \
             patch("agent.main.run_reasoning_cycle") as mock_cycle, \
             patch("agent.main._interruptible_sleep") as mock_sleep, \
             patch.dict("os.environ", {
                 "CLOUDMAP_NAMESPACE": "test.local",
                 "MCP_SERVICE_NAME": "test-mcp",
             }):

            mock_discover.return_value = "http://10.0.0.1:8000/sse"
            mock_create.return_value = (MagicMock(), MagicMock())
            mock_cycle.return_value = None
            # Initial delay completes, then shutdown after first cycle
            mock_sleep.side_effect = [False, True]

            await main()

            mock_discover.assert_called_once_with(
                namespace="test.local", service="test-mcp"
            )

    @pytest.mark.asyncio
    async def test_main_cycle_error_continues(self, capsys):
        """On cycle error, logs error and continues to next cycle."""
        call_count = [0]

        async def failing_cycle(*args, **kwargs):
            raise RuntimeError("test cycle failure")

        def sleep_side_effect(*args, **kwargs):
            """Allow initial delay, then 2 cycles, then shutdown."""
            call_count[0] += 1
            if call_count[0] >= 3:
                return True  # Signal shutdown
            return False  # Continue

        with patch("agent.main.discover_mcp_endpoint") as mock_discover, \
             patch("agent.main.create_agent") as mock_create, \
             patch("agent.main.run_reasoning_cycle", side_effect=failing_cycle), \
             patch("agent.main._interruptible_sleep", side_effect=sleep_side_effect):

            mock_discover.return_value = "http://1.2.3.4:8000/sse"
            mock_create.return_value = (MagicMock(), MagicMock())

            await main()

        # Verify error was logged (agent didn't crash)
        captured = capsys.readouterr()
        assert "cycle_error" in captured.out
        assert "test cycle failure" in captured.out

    @pytest.mark.asyncio
    async def test_main_reads_loop_interval_env(self, capsys):
        """Main reads LOOP_INTERVAL from environment variables."""
        with patch("agent.main.discover_mcp_endpoint") as mock_discover, \
             patch("agent.main.create_agent") as mock_create, \
             patch("agent.main.run_reasoning_cycle") as mock_cycle, \
             patch("agent.main._interruptible_sleep") as mock_sleep, \
             patch.dict("os.environ", {"LOOP_INTERVAL": "30"}):

            mock_discover.return_value = "http://1.2.3.4:8000/sse"
            mock_create.return_value = (MagicMock(), MagicMock())
            mock_cycle.return_value = None
            # Signal shutdown on initial delay
            mock_sleep.return_value = True

            await main()

        captured = capsys.readouterr()
        # Check that the configuration log includes loop_interval: 30
        log_lines = [json.loads(line) for line in captured.out.strip().split("\n") if line.strip()]
        config_logs = [l for l in log_lines if "loop_interval" in l.get("message", "")]
        # Also check in the initial_delay log
        delay_logs = [l for l in log_lines if "initial_delay_start" in l.get("message", "")]
        # The delay_seconds should be 30
        for log in delay_logs:
            msg = json.loads(log["message"])
            assert msg["delay_seconds"] == 30

    @pytest.mark.asyncio
    async def test_main_graceful_shutdown(self, capsys):
        """Main exits gracefully when shutdown signal is received."""
        with patch("agent.main.discover_mcp_endpoint") as mock_discover, \
             patch("agent.main.create_agent") as mock_create, \
             patch("agent.main.run_reasoning_cycle") as mock_cycle, \
             patch("agent.main._interruptible_sleep") as mock_sleep:

            mock_discover.return_value = "http://1.2.3.4:8000/sse"
            mock_client = MagicMock()
            mock_client.__aexit__ = AsyncMock()
            mock_create.return_value = (MagicMock(), mock_client)
            mock_cycle.return_value = {"session_id": "test", "trade_type": "shadow"}
            # Initial delay ok, then one cycle completes, then shutdown on sleep
            mock_sleep.side_effect = [False, True]

            await main()

        captured = capsys.readouterr()
        assert "agent_shutdown" in captured.out
        # Client cleanup should be attempted
        mock_client.__aexit__.assert_called_once()

    @pytest.mark.asyncio
    async def test_main_shutdown_during_initial_delay(self, capsys):
        """Main exits cleanly if shutdown arrives during initial delay."""
        with patch("agent.main.discover_mcp_endpoint") as mock_discover, \
             patch("agent.main.create_agent") as mock_create, \
             patch("agent.main.run_reasoning_cycle") as mock_cycle, \
             patch("agent.main._interruptible_sleep") as mock_sleep:

            mock_discover.return_value = "http://1.2.3.4:8000/sse"
            mock_create.return_value = (MagicMock(), MagicMock())
            mock_cycle.return_value = None
            # Shutdown arrives during initial delay
            mock_sleep.return_value = True

            await main()

        # No cycle should have been run
        mock_cycle.assert_not_called()

        captured = capsys.readouterr()
        assert "agent_shutdown" in captured.out
        assert "shutdown_during_initial_delay" in captured.out

    @pytest.mark.asyncio
    async def test_main_registers_signal_handlers(self):
        """Main registers SIGINT and SIGTERM handlers."""
        with patch("agent.main.discover_mcp_endpoint") as mock_discover, \
             patch("agent.main.create_agent") as mock_create, \
             patch("agent.main._interruptible_sleep") as mock_sleep, \
             patch("signal.signal") as mock_signal:

            mock_discover.return_value = "http://1.2.3.4:8000/sse"
            mock_create.return_value = (MagicMock(), MagicMock())
            mock_sleep.return_value = True  # Shutdown immediately

            await main()

            # Verify both signal handlers were registered
            signal_calls = [call[0][0] for call in mock_signal.call_args_list]
            assert signal.SIGINT in signal_calls
            assert signal.SIGTERM in signal_calls
