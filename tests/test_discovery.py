"""Unit tests for agent.discovery module."""

import socket
from unittest.mock import patch

import pytest

from agent.discovery import discover_mcp_endpoint


class TestDiscoverMcpEndpoint:
    """Tests for discover_mcp_endpoint function."""

    @patch("agent.discovery.socket.getaddrinfo")
    def test_resolves_on_first_attempt(self, mock_getaddrinfo):
        """Successful resolution on first DNS lookup returns correct URL."""
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.1.42", 8000))
        ]

        result = discover_mcp_endpoint()

        assert result == "http://10.0.1.42:8000/sse"
        mock_getaddrinfo.assert_called_once_with(
            "mcp-server.trading.local", 8000, socket.AF_INET, socket.SOCK_STREAM
        )

    @patch("agent.discovery.socket.getaddrinfo")
    def test_custom_parameters(self, mock_getaddrinfo):
        """Custom namespace, service, and port are used correctly."""
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.10", 9000))
        ]

        result = discover_mcp_endpoint(
            namespace="custom.local", service="my-service", port=9000
        )

        assert result == "http://192.168.1.10:9000/sse"
        mock_getaddrinfo.assert_called_once_with(
            "my-service.custom.local", 9000, socket.AF_INET, socket.SOCK_STREAM
        )

    @patch("agent.discovery.time.sleep")
    @patch("agent.discovery.socket.getaddrinfo")
    def test_retries_on_dns_failure_then_succeeds(
        self, mock_getaddrinfo, mock_sleep
    ):
        """Retries on gaierror and succeeds on subsequent attempt."""
        mock_getaddrinfo.side_effect = [
            socket.gaierror(socket.EAI_NONAME, "Name not found"),
            socket.gaierror(socket.EAI_NONAME, "Name not found"),
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 8000))],
        ]

        result = discover_mcp_endpoint(retry_interval=0.01, max_timeout=60.0)

        assert result == "http://10.0.0.5:8000/sse"
        assert mock_getaddrinfo.call_count == 3
        assert mock_sleep.call_count == 2

    @patch("agent.discovery.time.sleep")
    @patch("agent.discovery.socket.getaddrinfo")
    def test_exits_after_max_attempts_exhausted(
        self, mock_getaddrinfo, mock_sleep
    ):
        """Exits with non-zero code when all 5 attempts fail."""
        mock_getaddrinfo.side_effect = socket.gaierror(
            socket.EAI_NONAME, "Name not found"
        )

        with pytest.raises(SystemExit) as exc_info:
            discover_mcp_endpoint(
                max_attempts=5, retry_interval=0.01, max_timeout=60.0
            )

        assert exc_info.value.code == 1
        assert mock_getaddrinfo.call_count == 5

    @patch("agent.discovery.time.monotonic")
    @patch("agent.discovery.time.sleep")
    @patch("agent.discovery.socket.getaddrinfo")
    def test_exits_when_max_timeout_exceeded(
        self, mock_getaddrinfo, mock_sleep, mock_monotonic
    ):
        """Exits when total elapsed time exceeds max_timeout."""
        # Simulate time progressing past the 60s timeout
        mock_monotonic.side_effect = [0.0, 61.0]
        mock_getaddrinfo.side_effect = socket.gaierror(
            socket.EAI_NONAME, "Name not found"
        )

        with pytest.raises(SystemExit) as exc_info:
            discover_mcp_endpoint(max_timeout=60.0)

        assert exc_info.value.code == 1

    @patch("agent.discovery.socket.getaddrinfo")
    def test_exits_when_getaddrinfo_returns_empty(self, mock_getaddrinfo):
        """Exits when DNS returns empty result set."""
        mock_getaddrinfo.return_value = []

        with pytest.raises(SystemExit) as exc_info:
            discover_mcp_endpoint(max_attempts=1, retry_interval=0.01, max_timeout=60.0)

        assert exc_info.value.code == 1

    @patch("agent.discovery.time.sleep")
    @patch("agent.discovery.socket.getaddrinfo")
    def test_handles_os_error(self, mock_getaddrinfo, mock_sleep):
        """Handles generic OSError during resolution."""
        mock_getaddrinfo.side_effect = [
            OSError("Network unreachable"),
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.2.1", 8000))],
        ]

        result = discover_mcp_endpoint(retry_interval=0.01, max_timeout=60.0)

        assert result == "http://10.0.2.1:8000/sse"

    @patch("agent.discovery.socket.getaddrinfo")
    def test_returns_first_ip_from_multiple_results(self, mock_getaddrinfo):
        """Uses the first IP when multiple A records are returned."""
        mock_getaddrinfo.return_value = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.1.1", 8000)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.1.2", 8000)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.1.3", 8000)),
        ]

        result = discover_mcp_endpoint()

        assert result == "http://10.0.1.1:8000/sse"
