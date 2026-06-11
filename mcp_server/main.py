"""MCP Server entry point.

Initializes the FastMCP application with SSE transport on port 8000.
Orchestrates startup: token download, schwab client init, watchlist loading,
WebSocket streaming, tool registration, and token sync background task.

Structured JSON logging to stdout for CloudWatch ingestion.
"""

import asyncio
import json
import logging
import os
import sys
import time

from fastmcp import FastMCP

from .models import WatchlistState
from .streaming import StreamingDataStore, StreamingManager
from .token_manager import (
    download_token,
    init_schwab_client,
    parse_token_path,
    start_token_sync,
)
from .tools import init_tools, register_tools
from .watchlist import load_symbols, resolve_option_chains


class JSONFormatter(logging.Formatter):
    """Structured JSON log formatter for CloudWatch compatibility."""

    def format(self, record: logging.LogRecord) -> str:
        log_entry = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info and record.exc_info[0] is not None:
            log_entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_entry)


def configure_logging() -> None:
    """Configure structured JSON logging to stdout for CloudWatch."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JSONFormatter())

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    # Remove any existing handlers
    root_logger.handlers.clear()
    root_logger.addHandler(handler)


logger = logging.getLogger(__name__)


def _get_env(name: str) -> str:
    """Get a required environment variable or exit."""
    value = os.environ.get(name, "")
    if not value:
        logger.error(
            json.dumps({
                "event": "missing_env_var",
                "variable": name,
                "message": f"Required environment variable {name} is not set.",
            })
        )
        raise SystemExit(1)
    return value


async def startup() -> FastMCP:
    """Execute the MCP server startup sequence.

    Startup sequence:
    1. Configure structured JSON logging
    2. Parse SCHWAB_TOKEN_PATH into bucket/key
    3. Download token from S3
    4. Initialize schwab-py client
    5. Load symbols.json from S3
    6. Resolve option chains
    7. Create StreamingDataStore + StreamingManager
    8. Start WebSocket streaming
    9. Create WatchlistState
    10. Init and register tools
    11. Start token sync background task
    12. Return configured FastMCP app

    Returns:
        Configured FastMCP application ready to run.
    """
    start_time = time.time()

    # Step 1: Logging already configured in main()
    logger.info(json.dumps({"event": "startup_begin"}))

    # Step 2: Parse SCHWAB_TOKEN_PATH
    token_path_env = _get_env("SCHWAB_TOKEN_PATH")
    token_bucket, token_key = parse_token_path(token_path_env)
    logger.info(
        json.dumps({
            "event": "token_path_parsed",
            "bucket": token_bucket,
            "key": token_key,
        })
    )

    # Read other required env vars
    api_key = _get_env("SCHWAB_API_KEY")
    secret = _get_env("SCHWAB_SECRET")
    callback_url = _get_env("SCHWAB_CALLBACK_URL")
    account_hash = _get_env("SCHWAB_ACCOUNT_HASH")
    s3_bucket = _get_env("S3_BUCKET")

    # Step 3: Download token from S3
    local_token_path = download_token(token_bucket, token_key)
    logger.info(
        json.dumps({
            "event": "token_downloaded",
            "local_path": local_token_path,
        })
    )

    # Step 4: Initialize schwab-py client
    schwab_client = init_schwab_client(local_token_path, api_key, secret, callback_url)
    logger.info(json.dumps({"event": "schwab_client_ready"}))

    # Step 5: Load symbols.json from S3
    symbols, etag = load_symbols(s3_bucket, "config/symbols.json")
    logger.info(
        json.dumps({
            "event": "symbols_loaded",
            "count": len(symbols),
            "etag": etag,
        })
    )

    # Step 6: Resolve option chains
    chain_results = resolve_option_chains(schwab_client, symbols)
    all_option_symbols = []
    for _sym, (calls, puts) in chain_results.items():
        all_option_symbols.extend(calls)
        all_option_symbols.extend(puts)
    logger.info(
        json.dumps({
            "event": "option_chains_resolved",
            "equity_count": len(symbols),
            "option_count": len(all_option_symbols),
        })
    )

    # Step 7: Create StreamingDataStore + StreamingManager
    data_store = StreamingDataStore()
    streaming_manager = StreamingManager(data_store)
    logger.info(json.dumps({"event": "streaming_components_created"}))

    # Step 8: Start WebSocket streaming
    await streaming_manager.start_websocket(schwab_client, symbols, all_option_symbols)
    logger.info(json.dumps({"event": "websocket_streaming_started"}))

    # Step 9: Create WatchlistState
    watchlist_state = WatchlistState(
        symbols=symbols,
        etag=etag,
        equity_subscriptions=list(symbols),
        option_subscriptions=list(all_option_symbols),
    )
    logger.info(json.dumps({"event": "watchlist_state_created"}))

    # Step 10: Init and register tools
    mcp_app = FastMCP("trading-mcp-server")
    init_tools(
        fastmcp_app=mcp_app,
        schwab_client=schwab_client,
        account_hash=account_hash,
        data_store=data_store,
        watchlist_state=watchlist_state,
        streaming_manager=streaming_manager,
        s3_bucket=s3_bucket,
    )
    register_tools(mcp_app)
    logger.info(json.dumps({"event": "tools_registered"}))

    # Step 11: Start token sync background task
    asyncio.create_task(start_token_sync(local_token_path, token_bucket, token_key))
    logger.info(json.dumps({"event": "token_sync_started", "interval_seconds": 60}))

    elapsed = time.time() - start_time
    logger.info(
        json.dumps({
            "event": "startup_complete",
            "elapsed_seconds": round(elapsed, 2),
        })
    )

    return mcp_app


def main() -> None:
    """Main entry point for the MCP server."""
    # Step 1: Configure structured JSON logging
    configure_logging()

    logger.info(json.dumps({"event": "mcp_server_starting", "port": 8000}))

    # Run startup and get the configured app
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        mcp_app = loop.run_until_complete(startup())
    except SystemExit:
        raise
    except Exception as e:
        logger.error(
            json.dumps({
                "event": "startup_failed",
                "error": str(e),
            })
        )
        raise SystemExit(1)

    # Step 12: Run FastMCP with SSE transport on port 8000
    logger.info(
        json.dumps({
            "event": "mcp_server_ready",
            "transport": "sse",
            "port": 8000,
        })
    )
    mcp_app.run(transport="sse", host="0.0.0.0", port=8000)


if __name__ == "__main__":
    main()
