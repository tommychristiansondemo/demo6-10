"""Cloud Map service discovery for the MCP server endpoint.

Resolves the MCP server's IP address via AWS Cloud Map DiscoverInstances
API (for HTTP namespaces) with DNS fallback. Retries up to 5 times with
10-second intervals (max 60 seconds total). Exits non-zero if resolution fails.
"""

import json
import logging
import socket
import sys
import time

import boto3

logger = logging.getLogger(__name__)


def discover_mcp_endpoint(
    namespace: str = "trading.local",
    service: str = "mcp-server",
    port: int = 8000,
    max_attempts: int = 5,
    retry_interval: float = 10.0,
    max_timeout: float = 60.0,
) -> str:
    """Resolve the MCP server endpoint via Cloud Map DiscoverInstances API.

    Uses the AWS Cloud Map DiscoverInstances API to find registered
    service instances. Falls back to DNS if the API call fails.
    Returns the full SSE endpoint URL on success.

    Args:
        namespace: Cloud Map namespace (default: "trading.local").
        service: Cloud Map service name (default: "mcp-server").
        port: MCP server port (default: 8000).
        max_attempts: Maximum number of resolution attempts (default: 5).
        retry_interval: Seconds between retry attempts (default: 10.0).
        max_timeout: Maximum total time allowed for discovery (default: 60.0).

    Returns:
        The MCP server SSE endpoint URL: http://{resolved_ip}:{port}/sse

    Raises:
        SystemExit: If all retry attempts are exhausted without resolution.
    """
    start_time = time.monotonic()

    for attempt in range(1, max_attempts + 1):
        elapsed = time.monotonic() - start_time
        if elapsed >= max_timeout:
            _exit_with_failure(f"{service}.{namespace}", "Maximum discovery timeout exceeded")

        try:
            logger.info(
                json.dumps(
                    {
                        "event": "discovery_attempt",
                        "hostname": f"{service}.{namespace}",
                        "attempt": attempt,
                        "max_attempts": max_attempts,
                    }
                )
            )

            # Try Cloud Map DiscoverInstances API
            sd_client = boto3.client("servicediscovery")
            response = sd_client.discover_instances(
                NamespaceName=namespace,
                ServiceName=service,
                MaxResults=1,
            )

            instances = response.get("Instances", [])
            if not instances:
                raise RuntimeError("No instances registered in Cloud Map")

            # Get IP from instance attributes
            attrs = instances[0].get("Attributes", {})
            resolved_ip = attrs.get("AWS_INSTANCE_IPV4", "")

            if not resolved_ip:
                # Fallback: try DNS resolution
                hostname = f"{service}.{namespace}"
                results = socket.getaddrinfo(
                    hostname, port, socket.AF_INET, socket.SOCK_STREAM
                )
                if not results:
                    raise RuntimeError("No address from DNS or Cloud Map API")
                resolved_ip = results[0][4][0]

            endpoint_url = f"http://{resolved_ip}:{port}/sse"

            logger.info(
                json.dumps(
                    {
                        "event": "discovery_success",
                        "hostname": f"{service}.{namespace}",
                        "resolved_ip": resolved_ip,
                        "endpoint_url": endpoint_url,
                        "attempt": attempt,
                    }
                )
            )

            return endpoint_url

        except Exception as e:
            logger.warning(
                json.dumps(
                    {
                        "event": "discovery_retry",
                        "hostname": f"{service}.{namespace}",
                        "attempt": attempt,
                        "max_attempts": max_attempts,
                        "error": str(e),
                    }
                )
            )

            if attempt < max_attempts:
                remaining_timeout = max_timeout - (time.monotonic() - start_time)
                sleep_duration = min(retry_interval, remaining_timeout)
                if sleep_duration > 0:
                    time.sleep(sleep_duration)

    _exit_with_failure(f"{service}.{namespace}", "All retry attempts exhausted")


def _exit_with_failure(hostname: str, reason: str) -> None:
    """Log discovery failure and exit with non-zero status.

    Args:
        hostname: The hostname that failed to resolve.
        reason: Description of why discovery failed.
    """
    logger.error(
        json.dumps(
            {
                "event": "discovery_failed",
                "hostname": hostname,
                "reason": reason,
            }
        )
    )
    sys.exit(1)
