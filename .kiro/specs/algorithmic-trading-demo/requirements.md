# Requirements Document

## Introduction

A self-contained live algorithmic trading demo application for an AWS training class. A LangChain-based agent runs on AWS Fargate, waking every 90 seconds to reason over streamed market data and execute or shadow-log vertical spread option trades. The system is entirely AWS-native, observed through CloudWatch and X-Ray, with no user-facing frontend or API.

## Glossary

- **Agent**: The LangChain-based reasoning container (ECS Task 1) that evaluates market conditions and makes trade decisions every 90 seconds
- **MCP_Server**: The FastMCP container (ECS Task 2) that exposes trading tools over SSE transport and manages Schwab API connectivity
- **Vertical_Spread**: A defined-risk options strategy consisting of two legs (long and short) at different strike prices within the same expiration
- **Debit_Spread**: A vertical spread where the trader pays a net premium to open the position
- **Credit_Spread**: A vertical spread where the trader receives a net premium to open the position
- **Shadow_Trade**: A reasoning cycle where the Agent determines what trade it would have placed but does not execute due to insufficient buying power
- **Buying_Power**: The option buying power value reported by the Schwab account, representing available capital for new positions
- **Watchlist**: A JSON array of equity ticker symbols stored in S3 as symbols.json
- **ITM**: In-the-money — an option contract with intrinsic value (call strike below current price, put strike above current price)
- **Streamer**: The Schwab WebSocket connection that delivers real-time bid/ask/last quotes for subscribed equity and option symbols
- **Session_ID**: A UUID generated once at Agent container startup, used as partition key for trade decision records
- **Bootstrap_Script**: A shell script that creates all AWS infrastructure resources required by the system
- **Teardown_Script**: A shell script that destroys all AWS resources created by the Bootstrap_Script
- **Cloud_Map**: AWS Cloud Map service discovery used for inter-task communication within the VPC
- **ETag**: An S3 object version identifier used to detect changes to symbols.json between agent cycles

## Requirements

### Requirement 1: ECS Infrastructure Provisioning

**User Story:** As a training class instructor, I want a single bootstrap script that creates all AWS infrastructure, so that the demo environment can be stood up quickly and repeatably.

#### Acceptance Criteria

1. WHEN the Bootstrap_Script is executed, THE Bootstrap_Script SHALL create an ECS cluster, two ECR repositories, IAM task execution roles, IAM task roles, a Cloud Map namespace, two DynamoDB tables, an S3 bucket, and SSM parameters in us-east-1
2. WHEN all resources are created, THE Bootstrap_Script SHALL store the ECS cluster ARN, both ECR repository URIs, both IAM task role ARNs, both IAM task execution role ARNs, the Cloud Map namespace ID, both DynamoDB table names, and the S3 bucket name as individual SSM parameters
3. WHEN the Bootstrap_Script completes successfully, THE Bootstrap_Script SHALL print a pre-flight checklist that includes running the OAuth token script, pushing container images to ECR, and uploading symbols.json to the S3 bucket
4. WHEN the Teardown_Script is executed, THE Teardown_Script SHALL delete all resources created by the Bootstrap_Script including DynamoDB tables, S3 bucket contents, ECR images, ECS cluster, Cloud Map namespace, IAM roles, and SSM parameters
5. IF the Teardown_Script encounters a resource that does not exist, THEN THE Teardown_Script SHALL skip that resource and continue deleting the remaining resources
6. IF the Teardown_Script encounters an AWS error or dependency conflict when deleting a resource, THEN THE Teardown_Script SHALL log the error and continue attempting to delete the remaining resources
7. THE Agent SHALL assume an IAM task role with no long-lived AWS credentials
8. THE MCP_Server SHALL assume an IAM task role with no long-lived AWS credentials
9. IF the Bootstrap_Script is executed and any resource already exists, THEN THE Bootstrap_Script SHALL skip creation of that existing resource and continue with the remaining resources
10. IF the Bootstrap_Script fails to create a resource, THEN THE Bootstrap_Script SHALL print an error message indicating which resource failed and exit without deleting resources that were successfully created

### Requirement 2: Schwab OAuth Token Generation

**User Story:** As an operator, I want a standalone script that handles OAuth token generation and account discovery, so that I only need to provide API credentials and complete the browser login.

#### Acceptance Criteria

1. WHEN the operator executes get_schwab_token.sh, THE get_schwab_token.sh script SHALL read SCHWAB_API_KEY, SCHWAB_SECRET, and SCHWAB_CALLBACK_URL from the .env file
2. IF the .env file does not exist or any of SCHWAB_API_KEY, SCHWAB_SECRET, or SCHWAB_CALLBACK_URL are missing or empty, THEN THE get_schwab_token.sh script SHALL exit with an error message indicating which variables are missing
3. WHEN credentials are loaded, THE get_schwab_token.sh script SHALL launch Firefox with the Schwab OAuth authorization URL
4. WHEN the operator pastes the redirect URL at the terminal prompt, THE get_schwab_token.sh script SHALL exchange that URL for a token via schwab-py
5. IF the token exchange fails, THEN THE get_schwab_token.sh script SHALL exit with an error message indicating the exchange failure reason
6. WHEN the token is obtained, THE get_schwab_token.sh script SHALL upload the resulting token JSON to the S3 bucket and key specified by SCHWAB_TOKEN_PATH in the .env file
7. IF the S3 upload or account hash retrieval fails, THEN THE get_schwab_token.sh script SHALL exit with an error message indicating which operation failed and the failure reason
8. WHEN the token is uploaded, THE get_schwab_token.sh script SHALL call client.get_account_numbers() to retrieve the account hash
9. WHEN the account hash is retrieved, THE get_schwab_token.sh script SHALL write the account hash into the .env file at the SCHWAB_ACCOUNT_HASH placeholder
10. WHEN all steps complete successfully, THE get_schwab_token.sh script SHALL print a success summary confirming the token S3 URI and account hash written to .env

### Requirement 3: MCP Server Schwab Token Management

**User Story:** As the system, I want the MCP server to manage the Schwab token lifecycle automatically, so that the agent always has valid API access without manual intervention.

#### Acceptance Criteria

1. WHEN the MCP_Server starts, THE MCP_Server SHALL download the token file from the S3 bucket and key specified by SCHWAB_TOKEN_PATH within 10 seconds and pass the local file path to schwab-py for client initialization
2. WHILE the MCP_Server is running, THE MCP_Server SHALL upload the local token file to the same S3 path every 60 seconds to persist token refreshes performed by schwab-py
3. IF the token file does not exist in S3 at startup, THEN THE MCP_Server SHALL log an error message indicating the operator must run get_schwab_token.sh first and then terminate with a non-zero exit code
4. IF the S3 token sync upload fails, THEN THE MCP_Server SHALL log an error and retry on the next 60-second interval without terminating

### Requirement 4: Watchlist and Option Chain Management

**User Story:** As the system, I want the MCP server to dynamically manage watchlist subscriptions based on S3 configuration, so that the agent can trade on a configurable set of symbols.

#### Acceptance Criteria

1. WHEN the MCP_Server starts, THE MCP_Server SHALL load symbols.json from S3 and parse the JSON array of ticker strings, supporting between 1 and 50 symbols with each ticker being 1 to 10 uppercase characters
2. WHEN symbols are loaded, THE MCP_Server SHALL perform a single REST call per symbol to fetch the option chain and identify the 3 ITM calls and 3 ITM puts closest to the current stock price (least intrinsic value) for the current monthly expiration
3. IF a symbol has fewer than 3 ITM calls or fewer than 3 ITM puts available, THEN THE MCP_Server SHALL subscribe all available ITM contracts for that leg
4. IF a symbol has zero ITM calls and zero ITM puts available, THEN THE MCP_Server SHALL still subscribe to that symbol's equity quotes
5. WHEN option chains are identified, THE MCP_Server SHALL subscribe all equity symbols and all identified ITM option contract symbols to the Schwab WebSocket Streamer
6. THE MCP_Server SHALL store the current S3 ETag of symbols.json in memory after loading
7. WHEN the Agent invokes get_streamed_quotes or get_streamed_option_quotes, THE MCP_Server SHALL check the ETag of symbols.json in S3
8. IF the ETag has changed, THEN THE MCP_Server SHALL unsubscribe all current WebSocket subscriptions, re-read symbols.json, fetch fresh option chains, re-subscribe with the updated symbol and option list, and update the stored ETag
9. IF the S3 ETag check fails or symbols.json cannot be read during a refresh, THEN THE MCP_Server SHALL retain the current subscriptions unchanged and serve data from the existing symbol set
10. THE MCP_Server SHALL determine the current monthly expiration as the third Friday of the current month if the current date is on or before that Friday, or the next month's third Friday if the current date is after the current month's third Friday
11. IF symbols.json is empty or contains no valid ticker strings, THEN THE MCP_Server SHALL log an error, immediately terminate all existing WebSocket subscriptions, and operate with zero subscriptions until a valid symbols.json is detected on a subsequent ETag check

### Requirement 5: MCP Tool Interface

**User Story:** As the agent, I want a well-defined set of MCP tools for account data, market data, and order placement, so that I can reason and act on live market conditions.

#### Acceptance Criteria

1. THE MCP_Server SHALL expose a get_account_balances tool that returns current option buying power as a numeric dollar value from the Schwab account
2. THE MCP_Server SHALL expose a get_streamed_quotes tool that accepts a list of up to 50 equity symbols and returns the latest bid, ask, and last prices from the in-memory WebSocket data store
3. THE MCP_Server SHALL expose a get_streamed_option_quotes tool that accepts a list of up to 50 option contract symbols and returns the latest bid and ask prices from the in-memory WebSocket data store
4. THE MCP_Server SHALL expose a place_order tool that accepts symbol, spread_type (one of "debit" or "credit"), long_leg_contract, short_leg_contract, num_contracts (integer from 1 to 100), and limit_price (decimal from 0.01 to 999,999.99) parameters
5. WHEN place_order is invoked, THE MCP_Server SHALL construct and submit a multi-leg vertical spread limit order via schwab-py's order builder
6. WHEN an order is accepted by Schwab, THE place_order tool SHALL return the Schwab order ID
7. IF an order is rejected by Schwab, THEN THE place_order tool SHALL return the rejection reason
8. THE MCP_Server SHALL use SSE transport over HTTP for all MCP communication
9. THE Agent SHALL discover the MCP_Server endpoint via AWS Cloud_Map service discovery
10. IF place_order is invoked with invalid parameters, THE MCP_Server SHALL validate all parameters before submitting and return a comprehensive error listing all invalid parameters without submitting an order to Schwab
11. IF get_streamed_quotes or get_streamed_option_quotes is invoked with symbols that have no data available in the in-memory WebSocket data store, THEN THE MCP_Server SHALL omit those symbols from the response and include a list of symbols for which no data was available

### Requirement 6: Agent Reasoning Cycle

**User Story:** As the system, I want the agent to wake every 90 seconds and reason about the best vertical spread trade, so that the demo continuously evaluates and acts on market conditions.

#### Acceptance Criteria

1. WHILE the Agent is running, THE Agent SHALL execute a reasoning cycle every 90 seconds with a tolerance of plus or minus 5 seconds
2. WHEN a reasoning cycle starts, THE Agent SHALL check if the current time is within market hours of 9:30 AM to 4:00 PM Eastern Time
3. IF the current time is outside market hours, THEN THE Agent SHALL skip trade evaluation and log that the cycle was skipped due to market being closed, then wait for the next cycle
4. WHEN market hours are confirmed, THE Agent SHALL call get_account_balances to retrieve the current option Buying_Power
5. IF the call to get_account_balances fails, THEN THE Agent SHALL log an error message indicating the failure reason, skip the remainder of the reasoning cycle, and wait for the next cycle
6. IF Buying_Power is greater than or equal to $1,000, THEN THE Agent SHALL call get_streamed_quotes and get_streamed_option_quotes across all Watchlist symbols and evaluate each possible Vertical_Spread by reasoning about spread width, premium collected or paid, and probability of profit based on current bid/ask prices
7. IF no valid Vertical_Spread opportunities are found after evaluating all Watchlist symbols, THEN THE Agent SHALL log that no opportunities met trade criteria and wait for the next cycle
8. WHEN the Agent selects a Vertical_Spread opportunity, THE Agent SHALL determine the limit order price within the bid/ask spread of the spread's natural price, determine the number of contracts such that the total risk does not exceed the available Buying_Power, and call place_order
9. IF Buying_Power is less than $1,000, THEN THE Agent SHALL perform a Shadow_Trade by reasoning through what trade would have been placed, at what limit price, and for how many contracts, without calling place_order
10. THE Agent SHALL complete all reasoning and logging before any order is placed
11. THE Agent SHALL only execute defined-risk trades consisting of vertical debit spreads or vertical credit spreads
12. THE Agent SHALL use Claude Sonnet 4.5 via Amazon Bedrock in us-east-1 with on-demand pricing

### Requirement 7: Market Data Persistence

**User Story:** As a training class participant, I want market snapshots stored in DynamoDB, so that I can review historical price data from each agent cycle.

#### Acceptance Criteria

1. WHEN a reasoning cycle starts, THE Agent SHALL write the current streamed bid, ask, and last prices for all equity symbols to the market_snapshots DynamoDB table
2. WHEN a reasoning cycle starts, THE Agent SHALL write the current streamed bid and ask prices for all option contract symbols to the market_snapshots DynamoDB table
3. THE market_snapshots table SHALL use symbol as the partition key (String type) and timestamp in ISO 8601 format with millisecond precision as the sort key (String type)
4. THE market_snapshots table SHALL use on-demand pricing
5. THE Agent SHALL write all market snapshot records for a single reasoning cycle with the same timestamp value
6. IF a symbol has no streamed data available at the time of the write, THEN THE Agent SHALL omit that symbol from the market_snapshots batch for that cycle
7. IF streamed prices for a symbol are zero or negative, THEN THE Agent SHALL write those values to the market_snapshots table as valid market data

### Requirement 8: Trade Decision Persistence

**User Story:** As a training class participant, I want every trade decision recorded in DynamoDB, so that I can review the agent's full reasoning history.

#### Acceptance Criteria

1. WHEN the Agent completes a reasoning cycle with Buying_Power greater than or equal to $1,000, THE Agent SHALL write a record to the trade_decisions DynamoDB table containing session_id, timestamp, buying_power, the LangChain reasoning chain truncated to a maximum of 350KB, trade_type set to "real", symbol, spread_type, long_leg, short_leg, num_contracts, limit_price, and order_id or rejection_reason
2. WHEN the Agent completes a reasoning cycle with Buying_Power less than $1,000, THE Agent SHALL write a record to the trade_decisions DynamoDB table containing session_id, timestamp, buying_power, the LangChain reasoning chain truncated to a maximum of 350KB, trade_type set to "shadow", symbol, spread_type, long_leg, short_leg, num_contracts, and limit_price representing the trade that would have been placed
3. THE trade_decisions table SHALL use session_id as the partition key (String type) and timestamp in ISO 8601 format with millisecond precision as the sort key (String type)
4. THE trade_decisions table SHALL use on-demand pricing
5. WHEN the Agent container starts, THE Agent SHALL generate a Session_ID as a UUID and hold it in memory for the life of the task
6. IF a write to the trade_decisions DynamoDB table fails, THEN THE Agent SHALL retry the write up to 3 times with exponential backoff and log an error message indicating the failure reason and the record content that failed to persist
7. IF all 3 retry attempts for a trade_decisions DynamoDB write are exhausted, THEN THE Agent SHALL log the final failure and continue to the next reasoning cycle

### Requirement 9: Logging and Observability

**User Story:** As a training class instructor, I want structured logs and distributed tracing, so that participants can observe the agent's behavior through AWS-native tools.

#### Acceptance Criteria

1. WHILE the Agent is running, THE Agent SHALL emit structured JSON logs to CloudWatch Logs for every reasoning cycle including the session_id, cycle timestamp, reasoning chain, trade decision, and order outcome
2. WHILE the MCP_Server is running, THE MCP_Server SHALL emit structured JSON logs to CloudWatch Logs for all tool invocations including tool name, parameters, and response time, and for all WebSocket connection events including connect, disconnect, and subscription changes
3. THE Agent SHALL write logs to a dedicated CloudWatch Logs log group
4. THE MCP_Server SHALL write logs to a dedicated CloudWatch Logs log group separate from the Agent
5. THE Agent SHALL have X-Ray tracing enabled on its Fargate task definition
6. THE MCP_Server SHALL have X-Ray tracing enabled on its Fargate task definition

### Requirement 10: Service Discovery and Networking

**User Story:** As the system, I want the agent and MCP server to communicate within a private VPC using service discovery, so that no public endpoints are exposed.

#### Acceptance Criteria

1. THE Agent and MCP_Server SHALL run as separate tasks in the same ECS cluster and VPC, with security groups configured to allow inbound traffic only from within the VPC on the MCP_Server listening port
2. THE Agent SHALL discover the MCP_Server endpoint using AWS Cloud_Map, retrying resolution up to 5 times with a 10-second interval between attempts, within a maximum discovery timeout of 60 seconds
3. THE MCP_Server SHALL use SSE transport over HTTP for MCP protocol communication on a configured container port
4. THE system SHALL expose no public-facing endpoints or API Gateway resources, and all tasks SHALL use private subnets with no public IP assignment
5. THE Bootstrap_Script SHALL create a Cloud_Map namespace for service discovery between the Agent and MCP_Server
6. IF the Agent fails to resolve the MCP_Server endpoint via Cloud_Map after exhausting all retry attempts, THEN THE Agent SHALL log an error indicating the discovery failure reason and exit with a non-zero status code

### Requirement 11: Container Image Management

**User Story:** As an operator, I want container images built and pushed to ECR, so that Fargate can pull and run the latest code.

#### Acceptance Criteria

1. THE Bootstrap_Script SHALL create two ECR repositories, one for the Agent image and one for the MCP_Server image
2. THE project SHALL include a Dockerfile for the Agent and a Dockerfile for the MCP_Server, each sufficient to build a container image for its respective service
3. WHEN the operator builds and pushes container images, THE ECR repositories SHALL accept images tagged with a "latest" tag that the ECS task definitions reference
4. THE ECS task definitions SHALL reference container images from the ECR repositories using the "latest" tag
5. IF the referenced container image tag does not exist in the ECR repository when a Fargate task starts, THEN THE ECS service SHALL fail the task launch with an image pull error

### Requirement 12: Agent Continuous Operation

**User Story:** As the system, I want the agent to run indefinitely until the Fargate task is manually stopped, so that the demo operates continuously during the training class.

#### Acceptance Criteria

1. WHILE the Fargate task is running, THE Agent SHALL execute reasoning cycles continuously, waiting 90 seconds between the end of one cycle and the start of the next
2. WHEN the Fargate task is stopped by an operator, THE Agent SHALL terminate and perform no further reasoning cycles
3. WHEN the Agent container starts, THE Agent SHALL generate a Session_ID as a UUID and begin its first reasoning cycle after a 90-second initial delay
4. IF a reasoning cycle encounters an error, THEN THE Agent SHALL log the error and proceed to the next reasoning cycle after the standard 90-second wait, without terminating
