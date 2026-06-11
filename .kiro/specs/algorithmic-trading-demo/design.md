# Design Document

## Overview

This design describes a two-container algorithmic trading demo running on AWS Fargate. The system consists of:

1. **Agent (Task 1)** — A LangChain ReAct agent that wakes every 90 seconds, reasons over live market data, and either places vertical spread option trades or logs shadow trades when buying power is insufficient.
2. **MCP Server (Task 2)** — A FastMCP server exposing trading tools over SSE transport, managing Schwab API connectivity, WebSocket streaming, and order execution.

The containers discover each other via AWS Cloud Map private DNS within a shared VPC. No public endpoints exist. All persistence uses DynamoDB (market_snapshots, trade_decisions) and S3 (token storage, watchlist configuration). Shell scripts handle infrastructure bootstrap/teardown and OAuth pre-flight.

### Key Technology Choices

| Component | Technology | Rationale |
|-----------|-----------|-----------|
| Agent framework | LangChain + `langchain-mcp-adapters` | Direct MCP tool loading via `load_mcp_tools`, ReAct agent pattern |
| MCP server | FastMCP (Python) | Pythonic MCP server with built-in SSE transport |
| LLM | Claude Sonnet 4.5 via Amazon Bedrock | On-demand, no provisioned capacity needed |
| Brokerage API | schwab-py | Handles OAuth token lifecycle, streaming, orders |
| Service discovery | AWS Cloud Map private DNS | Native ECS integration, no custom DNS |
| Market data | schwab-py StreamClient (WebSocket) | Real-time bid/ask/last without polling |

## Architecture

```mermaid
graph TB
    subgraph VPC["VPC (us-east-1, private subnets)"]
        subgraph ECS["ECS Cluster"]
            Agent["Agent Task<br/>(LangChain + ReAct)"]
            MCP["MCP Server Task<br/>(FastMCP + SSE)"]
        end
        CloudMap["Cloud Map<br/>trading.local"]
    end

    Agent -->|"SSE over HTTP<br/>(mcp-server.trading.local:8000)"| MCP
    Agent -->|"DNS lookup"| CloudMap
    CloudMap -->|"A record"| MCP

    MCP -->|"WebSocket"| Schwab["Schwab Streamer"]
    MCP -->|"REST"| SchwabAPI["Schwab REST API"]
    MCP -->|"Read/Write token"| S3Token["S3 (token.json)"]
    MCP -->|"Read symbols"| S3Symbols["S3 (symbols.json)"]

    Agent -->|"Invoke model"| Bedrock["Amazon Bedrock<br/>(Claude Sonnet 4.5)"]
    Agent -->|"Write snapshots"| DDBSnapshots["DynamoDB<br/>market_snapshots"]
    Agent -->|"Write decisions"| DDBDecisions["DynamoDB<br/>trade_decisions"]

    Agent -->|"Logs"| CWAgent["CloudWatch Logs<br/>/ecs/trading-agent"]
    MCP -->|"Logs"| CWMCP["CloudWatch Logs<br/>/ecs/trading-mcp"]
```

### Request Flow (Single Reasoning Cycle)

```mermaid
sequenceDiagram
    participant Agent
    participant MCP as MCP Server
    participant Schwab as Schwab API
    participant DDB as DynamoDB
    participant Bedrock

    Agent->>Agent: Wake (90s timer)
    Agent->>Agent: Check market hours (9:30-16:00 ET)
    
    Agent->>MCP: get_account_balances()
    MCP->>Schwab: GET /accounts/{hash}
    Schwab-->>MCP: Account data
    MCP-->>Agent: {buying_power: 5000.00}

    Agent->>MCP: get_streamed_quotes(symbols)
    MCP->>MCP: Check S3 ETag (refresh if changed)
    MCP-->>Agent: {AAPL: {bid, ask, last}, ...}

    Agent->>MCP: get_streamed_option_quotes(contracts)
    MCP-->>Agent: {contract: {bid, ask}, ...}

    Agent->>DDB: BatchWrite market_snapshots
    
    Agent->>Bedrock: Reason over data (Claude Sonnet 4.5)
    Bedrock-->>Agent: Trade decision

    alt Buying Power >= $1000
        Agent->>MCP: place_order(spread_params)
        MCP->>Schwab: POST /orders
        Schwab-->>MCP: order_id
        MCP-->>Agent: {order_id: "123"}
    else Buying Power < $1000
        Agent->>Agent: Log shadow trade
    end

    Agent->>DDB: PutItem trade_decisions
```

## Components and Interfaces

### Component 1: Agent Container

**Responsibilities:**
- 90-second reasoning cycle loop
- Market hours gating (9:30 AM – 4:00 PM ET)
- MCP tool invocation via `langchain-mcp-adapters`
- Trade reasoning with Claude Sonnet 4.5
- DynamoDB persistence (market snapshots + trade decisions)
- Structured JSON logging

**Key modules:**

| Module | Purpose |
|--------|---------|
| `agent/main.py` | Entrypoint, session ID generation, cycle loop |
| `agent/reasoning.py` | LangChain agent setup, ReAct prompt, Bedrock LLM binding |
| `agent/discovery.py` | Cloud Map DNS resolution with retry logic |
| `agent/persistence.py` | DynamoDB writes for snapshots and decisions |
| `agent/market_hours.py` | Eastern time market hours check |

**Agent initialization:**

```python
# Pseudocode for agent startup
from langchain_mcp_adapters.tools import load_mcp_tools
from langchain_aws import ChatBedrock
from langchain.agents import create_react_agent

# Resolve MCP server via Cloud Map
mcp_url = discover_mcp_endpoint()  # mcp-server.trading.local:8000

# Connect to MCP server over SSE
async with MultiServerMCPClient(
    {"trading": {"url": f"http://{mcp_url}/sse", "transport": "sse"}}
) as client:
    tools = client.get_tools()
    
    llm = ChatBedrock(
        model_id="us.anthropic.claude-sonnet-4-5-20250514-v1:0",
        region_name="us-east-1"
    )
    
    agent = create_react_agent(llm, tools, prompt)
```

### Component 2: MCP Server Container

**Responsibilities:**
- FastMCP server with SSE transport on port 8000
- Schwab token lifecycle (download on start, upload every 60s)
- WebSocket streaming (equities + options)
- ETag-based watchlist refresh
- Option chain identification (3 ITM calls, 3 ITM puts per symbol)
- Order construction and submission

**Key modules:**

| Module | Purpose |
|--------|---------|
| `mcp_server/main.py` | FastMCP app creation, SSE transport startup |
| `mcp_server/tools.py` | MCP tool definitions (get_account_balances, get_streamed_quotes, etc.) |
| `mcp_server/streaming.py` | WebSocket connection, subscription management, in-memory data store |
| `mcp_server/token_manager.py` | S3 token download/upload, schwab-py client init |
| `mcp_server/watchlist.py` | symbols.json loading, ETag tracking, option chain resolution |
| `mcp_server/orders.py` | Vertical spread order construction via schwab-py |

**MCP Tool Interfaces:**

```python
from fastmcp import FastMCP

mcp = FastMCP("trading-mcp-server")

@mcp.tool()
async def get_account_balances() -> dict:
    """Returns current option buying power as a numeric dollar value."""
    ...

@mcp.tool()
async def get_streamed_quotes(symbols: list[str]) -> dict:
    """Returns latest bid, ask, last for up to 50 equity symbols."""
    ...

@mcp.tool()
async def get_streamed_option_quotes(symbols: list[str]) -> dict:
    """Returns latest bid, ask for up to 50 option contract symbols."""
    ...

@mcp.tool()
async def place_order(
    symbol: str,
    spread_type: str,  # "debit" or "credit"
    long_leg_contract: str,
    short_leg_contract: str,
    num_contracts: int,
    limit_price: float
) -> dict:
    """Places a vertical spread limit order. Returns order_id or rejection."""
    ...
```

### Component 3: Infrastructure Scripts

| Script | Purpose |
|--------|---------|
| `scripts/bootstrap.sh` | Creates all AWS resources, stores ARNs in SSM |
| `scripts/teardown.sh` | Deletes all AWS resources, handles missing/errors gracefully |
| `scripts/get_schwab_token.sh` | OAuth flow, token upload to S3, account hash discovery |

### Component 4: Streaming Data Store

The MCP server maintains an in-memory concurrent dictionary of latest quotes, updated in real-time by the WebSocket handler:

```python
# In-memory structure
equity_quotes: dict[str, EquityQuote]   # symbol -> {bid, ask, last, timestamp}
option_quotes: dict[str, OptionQuote]   # contract -> {bid, ask, timestamp}
```

The WebSocket runs in a background asyncio task. Quote data is overwritten on each tick (latest-value-wins). Tool handlers read from this store without blocking the WebSocket.

### Interface: Cloud Map Service Discovery

- **Namespace:** `trading.local` (private DNS, HTTP namespace)
- **Service:** `mcp-server`
- **FQDN:** `mcp-server.trading.local`
- **Port:** 8000
- **Agent resolution:** DNS A record lookup with 5 retries, 10s intervals

### Interface: MCP Transport

- **Transport:** SSE (Server-Sent Events over HTTP)
- **Endpoint:** `http://mcp-server.trading.local:8000/sse`
- **Protocol:** MCP protocol messages over SSE stream
- **Client library:** `langchain-mcp-adapters` `MultiServerMCPClient`

## Data Models

### DynamoDB: market_snapshots

| Attribute | Type | Description |
|-----------|------|-------------|
| symbol (PK) | String | Equity ticker or option contract symbol |
| timestamp (SK) | String | ISO 8601 with millisecond precision |
| bid | Number | Latest bid price |
| ask | Number | Latest ask price |
| last | Number | Latest last price (equities only) |
| record_type | String | "equity" or "option" |

**Capacity:** On-demand (pay-per-request)

### DynamoDB: trade_decisions

| Attribute | Type | Description |
|-----------|------|-------------|
| session_id (PK) | String | UUID generated at agent container startup |
| timestamp (SK) | String | ISO 8601 with millisecond precision |
| buying_power | Number | Account buying power at decision time |
| reasoning_chain | String | LangChain reasoning (truncated to 350KB max) |
| trade_type | String | "real" or "shadow" |
| symbol | String | Underlying equity symbol |
| spread_type | String | "debit" or "credit" |
| long_leg | String | Long leg option contract symbol |
| short_leg | String | Short leg option contract symbol |
| num_contracts | Number | Number of contracts |
| limit_price | Number | Limit order price |
| order_id | String | Schwab order ID (real trades, on success) |
| rejection_reason | String | Rejection reason (real trades, on failure) |

**Capacity:** On-demand (pay-per-request)

### S3 Objects

| Key | Content | Purpose |
|-----|---------|---------|
| `tokens/token.json` | Schwab OAuth token JSON | Token lifecycle management |
| `config/symbols.json` | JSON array of ticker strings | Watchlist configuration |

### SSM Parameters

| Parameter | Value |
|-----------|-------|
| `/trading-demo/ecs-cluster-arn` | ECS cluster ARN |
| `/trading-demo/ecr-agent-uri` | Agent ECR repository URI |
| `/trading-demo/ecr-mcp-uri` | MCP Server ECR repository URI |
| `/trading-demo/agent-task-role-arn` | Agent task role ARN |
| `/trading-demo/agent-execution-role-arn` | Agent task execution role ARN |
| `/trading-demo/mcp-task-role-arn` | MCP Server task role ARN |
| `/trading-demo/mcp-execution-role-arn` | MCP Server task execution role ARN |
| `/trading-demo/cloudmap-namespace-id` | Cloud Map namespace ID |
| `/trading-demo/dynamodb-snapshots-table` | market_snapshots table name |
| `/trading-demo/dynamodb-decisions-table` | trade_decisions table name |
| `/trading-demo/s3-bucket-name` | S3 bucket name |

### In-Memory Data Structures (MCP Server)

```python
@dataclass
class EquityQuote:
    symbol: str
    bid: float
    ask: float
    last: float
    timestamp: datetime

@dataclass
class OptionQuote:
    contract_symbol: str
    bid: float
    ask: float
    timestamp: datetime

@dataclass
class WatchlistState:
    symbols: list[str]
    etag: str
    equity_subscriptions: list[str]
    option_subscriptions: list[str]
```

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Option chain ITM selection correctness

*For any* equity symbol with a valid option chain, the selected ITM calls shall have strike prices below the current stock price ordered by decreasing strike (least intrinsic value first), and the selected ITM puts shall have strike prices above the current stock price ordered by increasing strike (least intrinsic value first), with at most 3 of each.

**Validates: Requirements 4.2, 4.3**

### Property 2: Place order parameter validation completeness

*For any* combination of place_order parameters, if any parameter is invalid (spread_type not in {"debit", "credit"}, num_contracts < 1 or > 100, limit_price < 0.01 or > 999999.99, or any required field is empty), the tool shall return an error listing all invalid parameters without submitting to Schwab.

**Validates: Requirements 5.10**

### Property 3: Market hours gating

*For any* timestamp outside 9:30 AM – 4:00 PM Eastern Time, the agent reasoning cycle shall skip trade evaluation and produce no trade decision record of type "real" or "shadow".

**Validates: Requirements 6.2, 6.3**

### Property 4: Buying power threshold determines trade type

*For any* completed reasoning cycle during market hours, if buying power >= $1000 the trade_type shall be "real", and if buying power < $1000 the trade_type shall be "shadow", and a shadow trade shall never invoke place_order.

**Validates: Requirements 6.6, 6.9, 8.1, 8.2**

### Property 5: Market snapshot consistency

*For any* single reasoning cycle, all market_snapshots records written shall share the same timestamp value, and the timestamp shall be a valid ISO 8601 string with millisecond precision.

**Validates: Requirements 7.5, 7.3**

### Property 6: Trade decision record completeness

*For any* trade decision record, it shall contain all required fields (session_id, timestamp, buying_power, reasoning_chain, trade_type, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price), and reasoning_chain shall not exceed 350KB, and trade_type shall be exactly "real" or "shadow".

**Validates: Requirements 8.1, 8.2, 8.3**

### Property 7: ETag-based watchlist refresh idempotence

*For any* sequence of get_streamed_quotes calls where the S3 ETag has not changed, the subscription set shall remain identical. When the ETag changes, the new subscription set shall reflect the updated symbols.json content.

**Validates: Requirements 4.7, 4.8**

### Property 8: Streamed quotes response correctness

*For any* invocation of get_streamed_quotes or get_streamed_option_quotes, symbols with no data in the in-memory store shall be omitted from the response, and a separate list of unavailable symbols shall be included.

**Validates: Requirements 5.11**

## Error Handling

### Agent Error Handling

| Scenario | Behavior |
|----------|----------|
| MCP server unreachable at startup | Retry Cloud Map resolution 5 times (10s intervals), exit non-zero after 60s |
| get_account_balances fails | Log error, skip cycle, wait 90s |
| MCP tool invocation timeout | Log error, skip cycle, wait 90s |
| DynamoDB write fails (trade_decisions) | Retry 3 times with exponential backoff, log and continue |
| DynamoDB write fails (market_snapshots) | Log error, continue cycle (non-critical) |
| Reasoning cycle exception | Log error, continue to next cycle |
| Bedrock API error | Log error, skip cycle, wait 90s |

### MCP Server Error Handling

| Scenario | Behavior |
|----------|----------|
| S3 token not found at startup | Log error instructing operator to run get_schwab_token.sh, exit non-zero |
| S3 token sync upload fails | Log error, retry on next 60s interval |
| WebSocket disconnect | Reconnect with exponential backoff |
| Option chain REST call fails | Skip that symbol, continue with remaining |
| ETag check fails during refresh | Retain current subscriptions unchanged |
| symbols.json empty or invalid | Log error, terminate all subscriptions, operate with zero until valid file detected |
| Order rejected by Schwab | Return rejection reason to agent (not an error) |
| Invalid place_order params | Return comprehensive error list without submitting |

### Infrastructure Script Error Handling

| Scenario | Behavior |
|----------|----------|
| Bootstrap: resource already exists | Skip creation, continue |
| Bootstrap: resource creation fails | Print error, exit (leave created resources) |
| Teardown: resource doesn't exist | Skip, continue |
| Teardown: AWS error/dependency conflict | Log error, continue deleting remaining |
| OAuth: .env missing or incomplete | Exit with message indicating missing vars |
| OAuth: token exchange fails | Exit with failure reason |
| OAuth: S3 upload fails | Exit with failure details |

## Testing Strategy

### Unit Tests

- **Market hours logic:** Verify boundary cases (9:29:59 → skip, 9:30:00 → proceed, 16:00:01 → skip)
- **Option chain selection:** Verify ITM filtering and ordering with various chain configurations
- **Order parameter validation:** Verify all boundary conditions and combined invalid params
- **ETag comparison logic:** Verify refresh triggers only on change
- **Trade decision serialization:** Verify field completeness and 350KB truncation
- **Monthly expiration calculation:** Verify third-Friday logic across months

### Property-Based Tests

Property-based testing is appropriate for this system because several components have pure-function logic with wide input spaces (option chain selection, parameter validation, timestamp formatting, market hours checks).

**Library:** `hypothesis` (Python)
**Minimum iterations:** 100 per property

Each property test is tagged:
- **Feature: algorithmic-trading-demo, Property 1:** ITM option selection
- **Feature: algorithmic-trading-demo, Property 2:** Order parameter validation
- **Feature: algorithmic-trading-demo, Property 3:** Market hours gating
- **Feature: algorithmic-trading-demo, Property 4:** Buying power threshold
- **Feature: algorithmic-trading-demo, Property 5:** Snapshot timestamp consistency
- **Feature: algorithmic-trading-demo, Property 6:** Trade decision completeness
- **Feature: algorithmic-trading-demo, Property 7:** ETag refresh idempotence
- **Feature: algorithmic-trading-demo, Property 8:** Streamed quotes response

### Integration Tests

- **Cloud Map resolution:** Verify DNS resolution with localstack or moto mock
- **DynamoDB writes:** Verify schema compliance with local DynamoDB
- **S3 token lifecycle:** Verify download/upload round-trip
- **Schwab API mocks:** Verify order construction produces valid schwab-py orders
- **SSE transport:** Verify FastMCP server responds to MCP protocol messages

### End-to-End Smoke Tests

- Bootstrap script creates all resources (validate SSM params populated)
- Teardown script removes all resources (validate SSM params gone)
- Agent starts and resolves MCP server within 60s
- MCP server starts, downloads token, connects WebSocket
- Full cycle executes during market hours with mock Schwab responses
