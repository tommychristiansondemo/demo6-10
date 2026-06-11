# Design Document

## Introduction

This document describes the architecture and implementation of `scripts/deploy.sh`, a bash script that automates container deployment for the algorithmic trading demo. The script builds Docker images, pushes them to ECR, registers ECS Fargate task definitions, and creates or updates ECS services for both the MCP server and trading agent containers.

The design follows the conventions established by `scripts/bootstrap.sh` — same environment variables, numbered progress steps, idempotent operations, and SSM-driven resource references.

## Architecture Overview

The deploy script is a single-file bash script organized as a linear pipeline of functions. It has no external dependencies beyond the AWS CLI and Docker.

```
┌──────────────────────────────────────────────────────┐
│                  scripts/deploy.sh                     │
├──────────────────────────────────────────────────────┤
│ 1. Read SSM Parameters                               │
│ 2. Authenticate Docker with ECR                      │
│ 3. Build & Push Docker Images (agent, mcp_server)    │
│ 4. Create CloudWatch Log Groups                      │
│ 5. Upload default symbols.json to S3 (if missing)    │
│ 6. Register ECS Task Definitions                     │
│ 7. Create or Update ECS Services                     │
│ 8. Wait for Service Stabilization                    │
└──────────────────────────────────────────────────────┘
```

## Script Structure

### Environment Variables and Defaults

```bash
#!/usr/bin/env bash
set -euo pipefail

AWS_REGION="${AWS_REGION:-us-east-1}"
PROJECT_PREFIX="${PROJECT_PREFIX:-trading-demo}"
# VPC_ID and SUBNET_IDS are required (no defaults)
```

### Function Definitions

| Function | Purpose |
|----------|---------|
| `ssm_get` | Retrieve a single SSM parameter value by name |
| `load_ssm_params` | Fetch all required infrastructure parameters from SSM |
| `ecr_login` | Authenticate Docker with ECR using `aws ecr get-login-password` |
| `build_and_push` | Build a Docker image from a directory, tag with ECR URI, and push |
| `create_log_group` | Create a CloudWatch log group (idempotent — ignores ResourceAlreadyExistsException) |
| `upload_default_symbols` | Check if `config/symbols.json` exists in S3; upload default if missing |
| `register_mcp_task_def` | Register the MCP server ECS task definition |
| `register_agent_task_def` | Register the agent ECS task definition |
| `create_or_update_service` | Create a new ECS service or update existing one with latest task def |
| `wait_for_stabilization` | Wait for ECS services to reach steady state |

### Execution Order

```bash
# Main execution flow
load_ssm_params          # Step 1
ecr_login                # Step 2
build_and_push "agent"   # Step 3
build_and_push "mcp"     # Step 4
create_log_group "agent" # Step 5
create_log_group "mcp"   # Step 6
upload_default_symbols   # Step 7
register_mcp_task_def    # Step 8
register_agent_task_def  # Step 9
create_or_update_service "mcp"   # Step 10
create_or_update_service "agent" # Step 11
wait_for_stabilization   # Step 12
print_summary            # Done
```

## Component Details

### SSM Parameter Retrieval

The `ssm_get` helper wraps `aws ssm get-parameter` and exits on failure:

```bash
ssm_get() {
  local name="$1"
  local value
  value=$(aws ssm get-parameter \
    --name "/${PROJECT_PREFIX}/${name}" \
    --query "Parameter.Value" \
    --output text \
    --region "$AWS_REGION" 2>/dev/null) || {
    echo "ERROR: Failed to retrieve SSM parameter: /${PROJECT_PREFIX}/${name}"
    exit 1
  }
  if [[ -z "$value" ]]; then
    echo "ERROR: SSM parameter /${PROJECT_PREFIX}/${name} is empty"
    exit 1
  fi
  echo "$value"
}
```

The `load_ssm_params` function retrieves all required parameters into shell variables:

```bash
load_ssm_params() {
  ECS_CLUSTER_ARN=$(ssm_get "ecs-cluster-arn")
  ECR_AGENT_URI=$(ssm_get "ecr-agent-uri")
  ECR_MCP_URI=$(ssm_get "ecr-mcp-uri")
  AGENT_EXECUTION_ROLE_ARN=$(ssm_get "agent-execution-role-arn")
  AGENT_TASK_ROLE_ARN=$(ssm_get "agent-task-role-arn")
  MCP_EXECUTION_ROLE_ARN=$(ssm_get "mcp-execution-role-arn")
  MCP_TASK_ROLE_ARN=$(ssm_get "mcp-task-role-arn")
  CLOUDMAP_SERVICE_ARN=$(ssm_get "cloudmap-service-arn")
  DYNAMODB_SNAPSHOTS_TABLE=$(ssm_get "dynamodb-snapshots-table")
  DYNAMODB_DECISIONS_TABLE=$(ssm_get "dynamodb-decisions-table")
  S3_BUCKET_NAME=$(ssm_get "s3-bucket-name")
}
```

### ECR Authentication

```bash
ecr_login() {
  local registry="${ECR_AGENT_URI%%/*}"
  aws ecr get-login-password --region "$AWS_REGION" \
    | docker login --username AWS --password-stdin "$registry" || {
    echo "ERROR: ECR authentication failed"
    exit 1
  }
}
```

### Docker Image Build and Push

```bash
build_and_push() {
  local name="$1"     # "agent" or "mcp_server"
  local ecr_uri="$2"  # Full ECR repository URI

  docker build -t "${PROJECT_PREFIX}-${name}" "./${name}" || {
    echo "ERROR: Docker build failed for ${name}"
    exit 1
  }

  docker tag "${PROJECT_PREFIX}-${name}:latest" "${ecr_uri}:latest"

  docker push "${ecr_uri}:latest" || {
    echo "ERROR: Docker push failed for ${name}"
    exit 1
  }
}
```

### CloudWatch Log Group Creation

Uses `create-log-group` and suppresses `ResourceAlreadyExistsException` for idempotency:

```bash
create_log_group() {
  local name="$1"  # e.g., "agent" or "mcp-server"
  local log_group="/ecs/${PROJECT_PREFIX}-${name}"

  aws logs create-log-group \
    --log-group-name "$log_group" \
    --region "$AWS_REGION" 2>/dev/null || true
}
```

Log group names follow the convention `/ecs/{PROJECT_PREFIX}-agent` and `/ecs/{PROJECT_PREFIX}-mcp-server`.

### Default Symbols File Upload

```bash
upload_default_symbols() {
  if aws s3api head-object \
    --bucket "$S3_BUCKET_NAME" \
    --key "config/symbols.json" \
    --region "$AWS_REGION" > /dev/null 2>&1; then
    echo "  config/symbols.json already exists, skipping upload."
    return 0
  fi

  # Upload inline default symbols
  local symbols_json='["AAPL","MSFT","GOOGL","AMZN","NVDA"]'
  echo "$symbols_json" | aws s3 cp - "s3://${S3_BUCKET_NAME}/config/symbols.json" \
    --region "$AWS_REGION" || {
    echo "ERROR: Failed to upload default symbols.json"
    exit 1
  }
}
```

#### Default symbols.json Content

```json
["AAPL", "MSFT", "GOOGL", "AMZN", "NVDA"]
```

A JSON array of stock ticker symbols representing large-cap tech stocks commonly used in demo scenarios.

## Task Definition Structure

### MCP Server Task Definition

```json
{
  "family": "trading-demo-mcp-server",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "512",
  "memory": "1024",
  "executionRoleArn": "<from SSM: mcp-execution-role-arn>",
  "taskRoleArn": "<from SSM: mcp-task-role-arn>",
  "containerDefinitions": [
    {
      "name": "mcp-server",
      "image": "<from SSM: ecr-mcp-uri>:latest",
      "essential": true,
      "portMappings": [
        {
          "containerPort": 8000,
          "protocol": "tcp"
        }
      ],
      "environment": [
        { "name": "AWS_DEFAULT_REGION", "value": "<AWS_REGION>" },
        { "name": "S3_BUCKET", "value": "<from SSM: s3-bucket-name>" },
        { "name": "SCHWAB_TOKEN_PATH", "value": "s3://<bucket>/config/schwab_token.json" },
        { "name": "SCHWAB_CALLBACK_URL", "value": "https://127.0.0.1" }
      ],
      "secrets": [
        {
          "name": "SCHWAB_API_KEY",
          "valueFrom": "/trading-demo/schwab-api-key"
        },
        {
          "name": "SCHWAB_SECRET",
          "valueFrom": "/trading-demo/schwab-secret"
        },
        {
          "name": "SCHWAB_ACCOUNT_HASH",
          "valueFrom": "/trading-demo/schwab-account-hash"
        }
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group": "/ecs/trading-demo-mcp-server",
          "awslogs-region": "<AWS_REGION>",
          "awslogs-stream-prefix": "mcp"
        }
      }
    }
  ]
}
```

#### Sensitive Environment Variable Handling

The MCP server requires Schwab API credentials (`SCHWAB_API_KEY`, `SCHWAB_SECRET`, `SCHWAB_ACCOUNT_HASH`). These are stored as SSM SecureString parameters under `/trading-demo/`. The task definition uses the ECS `secrets` block with `valueFrom` referencing the SSM parameter name. ECS retrieves and decrypts these at container launch time via the execution role (which needs `ssm:GetParameters` permission).

Non-sensitive values (`AWS_DEFAULT_REGION`, `S3_BUCKET`, `SCHWAB_TOKEN_PATH`, `SCHWAB_CALLBACK_URL`) are passed as plain `environment` entries.

### Agent Task Definition

```json
{
  "family": "trading-demo-agent",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "512",
  "memory": "1024",
  "executionRoleArn": "<from SSM: agent-execution-role-arn>",
  "taskRoleArn": "<from SSM: agent-task-role-arn>",
  "containerDefinitions": [
    {
      "name": "agent",
      "image": "<from SSM: ecr-agent-uri>:latest",
      "essential": true,
      "environment": [
        { "name": "AWS_DEFAULT_REGION", "value": "<AWS_REGION>" },
        { "name": "DYNAMODB_SNAPSHOTS_TABLE", "value": "<from SSM: dynamodb-snapshots-table>" },
        { "name": "DYNAMODB_DECISIONS_TABLE", "value": "<from SSM: dynamodb-decisions-table>" },
        { "name": "CLOUDMAP_NAMESPACE", "value": "trading.local" },
        { "name": "MCP_SERVICE_NAME", "value": "mcp-server" }
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group": "/ecs/trading-demo-agent",
          "awslogs-region": "<AWS_REGION>",
          "awslogs-stream-prefix": "agent"
        }
      }
    }
  ]
}
```

The agent has no port mappings (it connects outward to the MCP server via Cloud Map DNS) and no secrets (it uses IAM task role for AWS service access).

## ECS Service Configuration

### MCP Server Service

```bash
aws ecs create-service \
  --cluster "$ECS_CLUSTER_ARN" \
  --service-name "${PROJECT_PREFIX}-mcp-server" \
  --task-definition "${PROJECT_PREFIX}-mcp-server" \
  --desired-count 1 \
  --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={
    subnets=[${SUBNET_IDS}],
    securityGroups=[${SECURITY_GROUP_ID}],
    assignPublicIp=DISABLED
  }" \
  --service-registries "registryArn=${CLOUDMAP_SERVICE_ARN}" \
  --region "$AWS_REGION"
```

Key points:
- `assignPublicIp=DISABLED` — tasks run in private subnets
- `service-registries` — registers the task's IP with Cloud Map so the agent can discover it via DNS (`mcp-server.trading.local`)
- Single desired count (one MCP server instance)

### Agent Service

```bash
aws ecs create-service \
  --cluster "$ECS_CLUSTER_ARN" \
  --service-name "${PROJECT_PREFIX}-agent" \
  --task-definition "${PROJECT_PREFIX}-agent" \
  --desired-count 1 \
  --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={
    subnets=[${SUBNET_IDS}],
    securityGroups=[${SECURITY_GROUP_ID}],
    assignPublicIp=DISABLED
  }" \
  --region "$AWS_REGION"
```

The agent service has no service registry — it discovers the MCP server rather than being discovered.

### Create vs Update Logic

```bash
create_or_update_service() {
  local service_name="${PROJECT_PREFIX}-$1"
  local task_def="$2"
  local extra_args="${3:-}"

  # Check if service exists
  local status
  status=$(aws ecs describe-services \
    --cluster "$ECS_CLUSTER_ARN" \
    --services "$service_name" \
    --region "$AWS_REGION" \
    --query "services[0].status" \
    --output text 2>/dev/null) || status="MISSING"

  if [[ "$status" == "ACTIVE" ]]; then
    # Update existing service with latest task definition
    aws ecs update-service \
      --cluster "$ECS_CLUSTER_ARN" \
      --service "$service_name" \
      --task-definition "$task_def" \
      --force-new-deployment \
      --region "$AWS_REGION" > /dev/null
  else
    # Create new service
    aws ecs create-service \
      --cluster "$ECS_CLUSTER_ARN" \
      --service-name "$service_name" \
      --task-definition "$task_def" \
      --desired-count 1 \
      --launch-type FARGATE \
      --network-configuration "..." \
      $extra_args \
      --region "$AWS_REGION" > /dev/null
  fi
}
```

## Cloud Map Integration

The MCP server is discoverable via AWS Cloud Map. Here's how the pieces connect:

1. **Bootstrap** creates a Cloud Map HTTP namespace (`trading.local`) and registers a service (`mcp-server`) within it.
2. **Deploy** creates the MCP server ECS service with `--service-registries registryArn=<cloudmap-service-arn>`. This tells ECS to automatically register/deregister task IPs as instances in the Cloud Map service.
3. **At runtime**, the agent resolves `mcp-server.trading.local` via DNS, which returns the private IP of the running MCP server task. The agent then connects to `http://<ip>:8000/sse`.

The Cloud Map service ARN is stored in SSM by bootstrap and retrieved by the deploy script. The `registryArn` in the ECS service configuration points to this Cloud Map service.

## Subnet ID Handling

The `SUBNET_IDS` environment variable is a comma-separated string (e.g., `subnet-abc123,subnet-def456`). The script uses it directly in the `awsvpcConfiguration` since the AWS CLI accepts comma-separated subnet lists in that context.

For the JSON-based `register-task-definition`, subnet IDs are not needed (they're a service-level concern). For `create-service`, the subnets are formatted as a JSON array:

```bash
# Convert comma-separated to JSON array
SUBNET_JSON=$(echo "$SUBNET_IDS" | tr ',' '\n' | sed 's/.*/"&"/' | paste -sd',' | sed 's/^/[/;s/$/]/')
```

## Error Handling Strategy

1. **`set -euo pipefail`** — Any command failure immediately exits the script. Unset variables cause immediate failure. Pipe failures propagate.

2. **Explicit error messages** — Each critical operation has an `|| { echo "ERROR: ..."; exit 1; }` guard that prints a human-readable message before exiting.

3. **Idempotent operations** — Operations that may already be complete (log group creation, S3 upload) suppress expected errors via `2>/dev/null || true` or pre-check with head-object/describe-services.

4. **Non-zero exit codes** — Every failure path exits with a non-zero status, enabling CI/CD pipeline integration.

5. **Validation early** — SSM parameters are loaded and validated at the start, before any resource modifications. This prevents partial deployments.

## Data Models

### SSM Parameter Map

| SSM Path | Variable | Used By |
|----------|----------|---------|
| `/trading-demo/ecs-cluster-arn` | `ECS_CLUSTER_ARN` | Service creation |
| `/trading-demo/ecr-agent-uri` | `ECR_AGENT_URI` | Image build/push, task def |
| `/trading-demo/ecr-mcp-uri` | `ECR_MCP_URI` | Image build/push, task def |
| `/trading-demo/agent-execution-role-arn` | `AGENT_EXECUTION_ROLE_ARN` | Agent task def |
| `/trading-demo/agent-task-role-arn` | `AGENT_TASK_ROLE_ARN` | Agent task def |
| `/trading-demo/mcp-execution-role-arn` | `MCP_EXECUTION_ROLE_ARN` | MCP task def |
| `/trading-demo/mcp-task-role-arn` | `MCP_TASK_ROLE_ARN` | MCP task def |
| `/trading-demo/cloudmap-service-arn` | `CLOUDMAP_SERVICE_ARN` | MCP service registry |
| `/trading-demo/dynamodb-snapshots-table` | `DYNAMODB_SNAPSHOTS_TABLE` | Agent task def env |
| `/trading-demo/dynamodb-decisions-table` | `DYNAMODB_DECISIONS_TABLE` | Agent task def env |
| `/trading-demo/s3-bucket-name` | `S3_BUCKET_NAME` | Symbols upload, MCP task def env |
| `/trading-demo/schwab-api-key` | (SecureString) | MCP task def secrets |
| `/trading-demo/schwab-secret` | (SecureString) | MCP task def secrets |
| `/trading-demo/schwab-account-hash` | (SecureString) | MCP task def secrets |
| `/trading-demo/security-group-id` | `SECURITY_GROUP_ID` | Service network config |

### Security Group Retrieval

The security group ID is looked up by name since bootstrap stores it as a tagged resource. The deploy script retrieves it from SSM (bootstrap should store it) or falls back to an EC2 describe-security-groups lookup:

```bash
SECURITY_GROUP_ID=$(ssm_get "security-group-id" 2>/dev/null || \
  aws ec2 describe-security-groups \
    --filters "Name=group-name,Values=${PROJECT_PREFIX}-mcp-sg" "Name=vpc-id,Values=${VPC_ID}" \
    --query "SecurityGroups[0].GroupId" \
    --output text \
    --region "$AWS_REGION")
```

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: SSM Parameter Validation on Missing Values

*For any* required SSM parameter that is missing or returns an empty value, the deploy script SHALL exit with a non-zero status code and print an error message containing the name of the missing parameter.

**Validates: Requirements 11.3**

### Property 2: Task Definition Environment Variable Completeness

*For any* valid set of SSM parameter values, the generated MCP server task definition SHALL contain environment entries or secrets entries for all required keys (SCHWAB_TOKEN_PATH, SCHWAB_API_KEY, SCHWAB_SECRET, SCHWAB_CALLBACK_URL, SCHWAB_ACCOUNT_HASH, S3_BUCKET, AWS_DEFAULT_REGION), and the generated agent task definition SHALL contain environment entries for all required keys (DYNAMODB_SNAPSHOTS_TABLE, DYNAMODB_DECISIONS_TABLE, CLOUDMAP_NAMESPACE, MCP_SERVICE_NAME, AWS_DEFAULT_REGION).

**Validates: Requirements 6.3, 7.3**

### Property 3: Subnet ID Parsing Preserves All Subnets

*For any* comma-separated list of subnet IDs in the SUBNET_IDS environment variable, the generated ECS service network configuration SHALL include every subnet ID from the original list, with no additions or omissions.

**Validates: Requirements 8.4, 9.4**

### Property 4: Log Group Naming Convention

*For any* valid PROJECT_PREFIX string, the CloudWatch log group names generated by the deploy script SHALL follow the pattern `/ecs/{prefix}-agent` and `/ecs/{prefix}-mcp-server`, where `{prefix}` is the value of PROJECT_PREFIX.

**Validates: Requirements 5.3**

### Property 5: Environment Variable Defaults

*For any* execution where AWS_REGION is not set, the script SHALL use `us-east-1` as the default. *For any* execution where PROJECT_PREFIX is not set, the script SHALL use `trading-demo` as the default. *For any* execution where VPC_ID or SUBNET_IDS is not set, the script SHALL exit with a non-zero status.

**Validates: Requirements 13.2**

### Property 6: SSM Parameter Set Completeness

*For any* successful execution of the deploy script, the set of SSM parameters retrieved SHALL include at minimum: `ecs-cluster-arn`, `ecr-agent-uri`, `ecr-mcp-uri`, `agent-execution-role-arn`, `agent-task-role-arn`, `mcp-execution-role-arn`, `mcp-task-role-arn`, `cloudmap-service-arn`, `dynamodb-snapshots-table`, `dynamodb-decisions-table`, and `s3-bucket-name`.

**Validates: Requirements 11.2**
