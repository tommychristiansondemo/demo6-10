# Implementation Plan: Algorithmic Trading Demo

## Overview

This plan implements a two-container live algorithmic trading demo on AWS Fargate. The implementation proceeds bottom-up: shared data models and utilities first, then the MCP server (tools, streaming, token management), then the agent (reasoning, persistence, discovery), then infrastructure scripts and Dockerfiles, and finally integration wiring. Each task builds on previous outputs so there is no orphaned code.

## Tasks

- [x] 1. Set up project structure and shared data models
  - [x] 1.1 Create project directory structure and dependency files
    - Create `agent/`, `mcp_server/`, `scripts/`, `tests/` directories
    - Create `agent/requirements.txt` with langchain, langchain-mcp-adapters, langchain-aws, boto3, python-dateutil
    - Create `mcp_server/requirements.txt` with fastmcp, schwab-py, boto3
    - Create `tests/requirements.txt` with pytest, hypothesis
    - Create `__init__.py` files for agent and mcp_server packages
    - _Requirements: 11.2_

  - [x] 1.2 Define shared data models and constants
    - Create `mcp_server/models.py` with `EquityQuote`, `OptionQuote`, `WatchlistState` dataclasses
    - Create `agent/models.py` with `TradeDecision` dataclass containing all required fields (session_id, timestamp, buying_power, reasoning_chain, trade_type, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price, order_id, rejection_reason)
    - Create `agent/constants.py` with MARKET_OPEN (9:30), MARKET_CLOSE (16:00), CYCLE_INTERVAL (90), BUYING_POWER_THRESHOLD (1000), MAX_REASONING_KB (350)
    - _Requirements: 8.1, 8.2, 6.1_

- [x] 2. Implement MCP server token management
  - [x] 2.1 Implement token manager module
    - Create `mcp_server/token_manager.py`
    - Implement `download_token(bucket, key)` that downloads token.json from S3 to a local temp path
    - Implement `upload_token(local_path, bucket, key)` for periodic sync
    - Implement `start_token_sync(local_path, bucket, key, interval=60)` as a background asyncio task
    - On startup failure (token not found), log error instructing operator to run get_schwab_token.sh and raise SystemExit
    - On upload failure, log error and retry on next interval
    - Initialize schwab-py client with the local token file path
    - _Requirements: 3.1, 3.2, 3.3, 3.4_

- [x] 3. Implement MCP server watchlist and option chain management
  - [x] 3.1 Implement watchlist module
    - Create `mcp_server/watchlist.py`
    - Implement `load_symbols(bucket, key)` that reads symbols.json, parses array of 1-50 uppercase tickers (1-10 chars each), and returns symbols list + ETag
    - Implement `check_etag(bucket, key, current_etag)` that returns whether ETag has changed
    - Implement `get_monthly_expiration(date)` computing third Friday of current month (or next month if past)
    - Implement `select_itm_options(chain, current_price)` selecting up to 3 ITM calls (strikes below price, descending) and up to 3 ITM puts (strikes above price, ascending)
    - Implement `resolve_option_chains(client, symbols)` making one REST call per symbol to get option chain and identify ITM contracts
    - Handle edge cases: fewer than 3 ITM contracts available, zero ITM contracts, empty symbols.json
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.10, 4.11_

  - [x] 3.2 Write property test for ITM option selection (Property 1)
    - **Property 1: Option chain ITM selection correctness**
    - Generate random option chains with hypothesis (varying strikes, prices)
    - Assert ITM calls have strike < current price, ordered by decreasing strike, max 3
    - Assert ITM puts have strike > current price, ordered by increasing strike, max 3
    - **Validates: Requirements 4.2, 4.3**

  - [x] 3.3 Write property test for ETag-based watchlist refresh (Property 7)
    - **Property 7: ETag-based watchlist refresh idempotence**
    - Generate sequences of ETag values (some unchanged, some changed) with hypothesis
    - Assert unchanged ETag produces identical subscription set
    - Assert changed ETag produces subscription set matching new symbols.json content
    - **Validates: Requirements 4.7, 4.8**

- [x] 4. Implement MCP server WebSocket streaming
  - [x] 4.1 Implement streaming module
    - Create `mcp_server/streaming.py`
    - Implement `StreamingDataStore` class with concurrent dict for equity_quotes and option_quotes
    - Implement `start_websocket(client, equity_symbols, option_symbols, data_store)` that connects schwab-py StreamClient and subscribes
    - Implement WebSocket message handler that updates data_store on each tick (latest-value-wins)
    - Implement `unsubscribe_all()` and `resubscribe(equity_symbols, option_symbols)` for watchlist refresh
    - Implement reconnection with exponential backoff on disconnect
    - _Requirements: 4.5, 5.2, 5.3_

- [x] 5. Implement MCP server order construction
  - [x] 5.1 Implement orders module
    - Create `mcp_server/orders.py`
    - Implement `validate_order_params(symbol, spread_type, long_leg, short_leg, num_contracts, limit_price)` that checks all constraints and returns list of all violations
    - Implement `build_vertical_spread_order(symbol, spread_type, long_leg, short_leg, num_contracts, limit_price)` using schwab-py order builder
    - Implement `submit_order(client, account_hash, order)` that submits and returns order_id or rejection_reason
    - Validation: spread_type in {"debit", "credit"}, num_contracts 1-100, limit_price 0.01-999999.99, no empty fields
    - _Requirements: 5.4, 5.5, 5.6, 5.7, 5.10_

  - [x] 5.2 Write property test for order parameter validation (Property 2)
    - **Property 2: Place order parameter validation completeness**
    - Generate random combinations of valid and invalid parameters with hypothesis
    - Assert any invalid combination returns error listing ALL invalid params
    - Assert no order is submitted when any parameter is invalid
    - **Validates: Requirements 5.10**

- [x] 6. Implement MCP server FastMCP tools and entry point
  - [x] 6.1 Implement MCP tool definitions
    - Create `mcp_server/tools.py`
    - Implement `get_account_balances()` tool calling schwab-py client for account data, returning option buying power as numeric value
    - Implement `get_streamed_quotes(symbols)` tool reading from StreamingDataStore, checking ETag before responding, omitting symbols with no data, including unavailable_symbols list
    - Implement `get_streamed_option_quotes(symbols)` tool with same ETag check and unavailable symbol handling
    - Implement `place_order(symbol, spread_type, long_leg, short_leg, num_contracts, limit_price)` tool that validates then submits
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.8, 5.11_

  - [x] 6.2 Write property test for streamed quotes response (Property 8)
    - **Property 8: Streamed quotes response correctness**
    - Generate random data stores (some symbols present, some absent) with hypothesis
    - Assert symbols with no data are omitted from response
    - Assert unavailable_symbols list contains exactly the symbols with no data
    - **Validates: Requirements 5.11**

  - [x] 6.3 Implement MCP server entry point
    - Create `mcp_server/main.py`
    - Initialize FastMCP app with SSE transport on port 8000
    - On startup: download token, init schwab client, load watchlist, start WebSocket, start token sync
    - Register all tools from tools.py
    - Implement structured JSON logging to stdout for CloudWatch
    - _Requirements: 5.8, 3.1, 9.2, 9.4_

- [x] 7. Checkpoint - MCP server complete
  - Ensure all tests pass, ask the user if questions arise.

- [x] 8. Implement agent market hours and discovery
  - [x] 8.1 Implement market hours module
    - Create `agent/market_hours.py`
    - Implement `is_market_open(now=None)` that checks if current time is between 9:30 AM and 4:00 PM Eastern Time
    - Use `zoneinfo` for Eastern time handling
    - Handle boundary cases: 9:30:00 is open, 16:00:00 is closed
    - _Requirements: 6.2, 6.3_

  - [x] 8.2 Write property test for market hours gating (Property 3)
    - **Property 3: Market hours gating**
    - Generate random timestamps with hypothesis across all hours
    - Assert timestamps outside 9:30-16:00 ET return False
    - Assert timestamps within 9:30-16:00 ET return True
    - **Validates: Requirements 6.2, 6.3**

  - [x] 8.3 Implement Cloud Map discovery module
    - Create `agent/discovery.py`
    - Implement `discover_mcp_endpoint(namespace="trading.local", service="mcp-server", port=8000)` that resolves DNS A record
    - Implement retry logic: 5 attempts, 10-second intervals, max 60 seconds total
    - On exhausted retries, log error and exit non-zero
    - Return `http://{resolved_ip}:8000/sse` URL
    - _Requirements: 5.9, 10.2, 10.6_

- [x] 9. Implement agent persistence layer
  - [x] 9.1 Implement DynamoDB persistence module
    - Create `agent/persistence.py`
    - Implement `write_market_snapshots(table_name, snapshots, timestamp)` using BatchWriteItem, all records sharing same timestamp (ISO 8601 with ms)
    - Implement `write_trade_decision(table_name, decision)` with 3 retries and exponential backoff
    - Truncate reasoning_chain to 350KB max before write
    - On snapshot write failure: log and continue (non-critical)
    - On decision write failure after 3 retries: log final failure and continue
    - _Requirements: 7.1, 7.2, 7.3, 7.5, 7.6, 8.1, 8.2, 8.5, 8.6, 8.7_

  - [x] 9.2 Write property test for market snapshot consistency (Property 5)
    - **Property 5: Market snapshot consistency**
    - Generate random sets of snapshots with hypothesis
    - Assert all records in a batch share the same timestamp
    - Assert timestamp is valid ISO 8601 with millisecond precision
    - **Validates: Requirements 7.5, 7.3**

  - [x] 9.3 Write property test for trade decision completeness (Property 6)
    - **Property 6: Trade decision record completeness**
    - Generate random trade decision records with hypothesis
    - Assert all required fields present (session_id, timestamp, buying_power, reasoning_chain, trade_type, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price)
    - Assert reasoning_chain <= 350KB
    - Assert trade_type is exactly "real" or "shadow"
    - **Validates: Requirements 8.1, 8.2, 8.3**

- [x] 10. Implement agent reasoning cycle
  - [x] 10.1 Implement reasoning module
    - Create `agent/reasoning.py`
    - Implement `create_agent(mcp_url)` that connects MultiServerMCPClient over SSE, loads tools, creates ChatBedrock with Claude Sonnet 4.5 (us.anthropic.claude-sonnet-4-5-20250514-v1:0), builds ReAct agent
    - Implement `run_reasoning_cycle(agent, session_id, persistence)` orchestrating: check market hours → get balances → get quotes → write snapshots → reason → place order or shadow → write decision
    - Buying power >= $1000: trade_type="real", call place_order
    - Buying power < $1000: trade_type="shadow", no place_order call
    - Skip cycle on: market closed, get_account_balances failure, MCP tool timeout, Bedrock error
    - _Requirements: 6.1, 6.2, 6.4, 6.5, 6.6, 6.8, 6.9, 6.10, 6.11, 6.12_

  - [x] 10.2 Write property test for buying power threshold (Property 4)
    - **Property 4: Buying power threshold determines trade type**
    - Generate random buying power values with hypothesis
    - Assert buying_power >= 1000 → trade_type is "real"
    - Assert buying_power < 1000 → trade_type is "shadow" and place_order is never called
    - **Validates: Requirements 6.6, 6.9, 8.1, 8.2**

  - [x] 10.3 Implement agent entry point
    - Create `agent/main.py`
    - Generate session_id (UUID) at startup
    - Discover MCP endpoint via Cloud Map
    - Enter infinite loop: run reasoning cycle, sleep 90 seconds
    - Initial 90-second delay before first cycle
    - On cycle error: log and continue to next cycle
    - Implement structured JSON logging to stdout for CloudWatch
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 8.5, 9.1, 9.3_

- [x] 11. Checkpoint - Agent and MCP server code complete
  - Ensure all tests pass, ask the user if questions arise.

- [x] 12. Implement infrastructure scripts
  - [x] 12.1 Implement bootstrap script
    - Create `scripts/bootstrap.sh`
    - Create ECS cluster, 2 ECR repos, IAM task execution roles (with CloudWatch, ECR, X-Ray permissions), IAM task roles (agent: DynamoDB, Bedrock, S3 read; MCP: S3, Schwab), Cloud Map namespace, 2 DynamoDB tables (on-demand, correct key schemas), S3 bucket
    - Store all ARNs/names as SSM parameters under `/trading-demo/` prefix
    - Skip creation of already-existing resources
    - Exit on creation failure without deleting successful resources
    - Print pre-flight checklist on success
    - _Requirements: 1.1, 1.2, 1.3, 1.7, 1.8, 1.9, 1.10_

  - [x] 12.2 Implement teardown script
    - Create `scripts/teardown.sh`
    - Delete all resources: SSM params, ECS cluster, ECR repos (with images), IAM roles/policies, Cloud Map namespace, DynamoDB tables, S3 bucket (empty first)
    - Skip non-existent resources gracefully
    - Log errors and continue on failures/dependency conflicts
    - _Requirements: 1.4, 1.5, 1.6_

  - [x] 12.3 Implement OAuth token script
    - Create `scripts/get_schwab_token.sh`
    - Read SCHWAB_API_KEY, SCHWAB_SECRET, SCHWAB_CALLBACK_URL from .env
    - Exit with error if .env missing or vars empty
    - Launch Firefox with Schwab OAuth URL
    - Prompt operator for redirect URL, exchange for token via schwab-py
    - Upload token to S3 (SCHWAB_TOKEN_PATH from .env)
    - Call client.get_account_numbers() for account hash
    - Write SCHWAB_ACCOUNT_HASH to .env
    - Print success summary
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 2.10_

- [x] 13. Implement Dockerfiles
  - [x] 13.1 Create Agent Dockerfile
    - Create `agent/Dockerfile`
    - Python 3.12 slim base
    - Install requirements, copy agent source
    - Set entrypoint to `python -m agent.main`
    - Configure env vars: AWS_DEFAULT_REGION, DYNAMODB_SNAPSHOTS_TABLE, DYNAMODB_DECISIONS_TABLE, CLOUDMAP_NAMESPACE, MCP_SERVICE_NAME
    - _Requirements: 11.2, 11.3, 11.4_

  - [x] 13.2 Create MCP Server Dockerfile
    - Create `mcp_server/Dockerfile`
    - Python 3.12 slim base
    - Install requirements, copy mcp_server source
    - Set entrypoint to `python -m mcp_server.main`
    - Expose port 8000
    - Configure env vars: AWS_DEFAULT_REGION, SCHWAB_TOKEN_PATH, S3_BUCKET, SCHWAB_ACCOUNT_HASH
    - _Requirements: 11.2, 11.3, 11.4_

- [x] 14. Wire components and integration verification
  - [x] 14.1 Wire MCP server components together
    - Ensure `mcp_server/main.py` properly initializes token_manager, watchlist, streaming, and registers all tools
    - Verify ETag check is called on every get_streamed_quotes/get_streamed_option_quotes invocation
    - Verify token sync background task runs alongside SSE server
    - _Requirements: 3.1, 3.2, 4.7, 5.8_

  - [x] 14.2 Wire agent components together
    - Ensure `agent/main.py` properly sequences: session_id gen → discovery → agent creation → cycle loop
    - Verify cycle handles all skip conditions (market closed, balance error, tool timeout, bedrock error)
    - Verify persistence calls for both snapshots and decisions
    - _Requirements: 12.1, 12.3, 6.2, 6.5_

  - [x] 14.3 Write integration tests
    - Test Cloud Map resolution with mocked DNS
    - Test DynamoDB writes with mocked DynamoDB (moto)
    - Test S3 token lifecycle round-trip with mocked S3
    - Test FastMCP server responds to MCP protocol messages
    - Test order construction produces valid schwab-py orders
    - _Requirements: 10.2, 7.1, 3.1, 5.8, 5.5_

- [x] 15. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional and can be skipped for faster MVP
- Each task references specific requirements for traceability
- Checkpoints ensure incremental validation
- Property tests validate universal correctness properties using Hypothesis
- Unit tests validate specific examples and edge cases
- All code is Python; the design specifies Python explicitly throughout
- Infrastructure scripts are bash (bootstrap.sh, teardown.sh, get_schwab_token.sh)

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.2"] },
    { "id": 1, "tasks": ["2.1", "3.1", "5.1", "8.1", "8.3"] },
    { "id": 2, "tasks": ["3.2", "3.3", "4.1", "5.2", "8.2"] },
    { "id": 3, "tasks": ["6.1", "9.1"] },
    { "id": 4, "tasks": ["6.2", "6.3", "9.2", "9.3"] },
    { "id": 5, "tasks": ["10.1"] },
    { "id": 6, "tasks": ["10.2", "10.3"] },
    { "id": 7, "tasks": ["12.1", "12.2", "12.3", "13.1", "13.2"] },
    { "id": 8, "tasks": ["14.1", "14.2"] },
    { "id": 9, "tasks": ["14.3"] }
  ]
}
```
