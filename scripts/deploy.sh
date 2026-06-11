#!/usr/bin/env bash
set -euo pipefail

###############################################################################
# deploy.sh — Builds, pushes, and deploys containers for the algorithmic trading demo
#
# Environment variables (required):
#   VPC_ID           — VPC ID for ECS tasks and security groups
#   SUBNET_IDS       — Comma-separated private subnet IDs
#
# Environment variables (optional):
#   AWS_REGION       — AWS region (default: us-east-1)
#   PROJECT_PREFIX   — Resource name prefix (default: trading-demo)
#
# Prerequisites:
#   - bootstrap.sh has been run successfully (SSM parameters exist)
#   - Docker daemon is running
#   - AWS CLI is configured with appropriate permissions
#
# This script is idempotent: safe to run multiple times.
###############################################################################

# --- Configuration -----------------------------------------------------------
AWS_REGION="${AWS_REGION:-us-east-1}"
PROJECT_PREFIX="${PROJECT_PREFIX:-trading-demo}"

if [[ -z "${VPC_ID:-}" ]]; then
  echo "ERROR: VPC_ID environment variable is required"
  exit 1
fi

if [[ -z "${SUBNET_IDS:-}" ]]; then
  echo "ERROR: SUBNET_IDS environment variable is required"
  exit 1
fi

echo "============================================================"
echo " Algorithmic Trading Demo — Deploy"
echo "============================================================"
echo " Region:      ${AWS_REGION}"
echo " VPC:         ${VPC_ID}"
echo " Subnets:     ${SUBNET_IDS}"
echo " Prefix:      ${PROJECT_PREFIX}"
echo "============================================================"
echo ""

# --- Helper functions --------------------------------------------------------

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

load_ssm_params() {
  ECS_CLUSTER_ARN=$(ssm_get "ecs-cluster-arn")
  ECR_AGENT_URI=$(ssm_get "ecr-agent-uri")
  ECR_MCP_URI=$(ssm_get "ecr-mcp-uri")
  AGENT_EXECUTION_ROLE_ARN=$(ssm_get "agent-execution-role-arn")
  AGENT_TASK_ROLE_ARN=$(ssm_get "agent-task-role-arn")
  MCP_EXECUTION_ROLE_ARN=$(ssm_get "mcp-execution-role-arn")
  MCP_TASK_ROLE_ARN=$(ssm_get "mcp-task-role-arn")
  CLOUDMAP_SERVICE_ARN=$(ssm_get "cloudmap-service-arn")
  SECURITY_GROUP_ID=$(ssm_get "security-group-id")
  DYNAMODB_SNAPSHOTS_TABLE=$(ssm_get "dynamodb-snapshots-table")
  DYNAMODB_DECISIONS_TABLE=$(ssm_get "dynamodb-decisions-table")
  S3_BUCKET_NAME=$(ssm_get "s3-bucket-name")
}

ecr_login() {
  local registry="${ECR_AGENT_URI%%/*}"
  aws ecr get-login-password --region "$AWS_REGION" \
    | docker login --username AWS --password-stdin "$registry" || {
    echo "ERROR: ECR authentication failed"
    exit 1
  }
}

build_and_push() {
  local name="$1"
  local ecr_uri="$2"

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

create_log_group() {
  local name="$1"
  local log_group="/ecs/${PROJECT_PREFIX}-${name}"

  aws logs create-log-group \
    --log-group-name "$log_group" \
    --region "$AWS_REGION" 2>/dev/null || true

  echo "  Log group: ${log_group}"
}

upload_default_symbols() {
  if aws s3api head-object \
    --bucket "$S3_BUCKET_NAME" \
    --key "config/symbols.json" \
    --region "$AWS_REGION" > /dev/null 2>&1; then
    echo "  config/symbols.json already exists, skipping upload."
    return 0
  fi

  local symbols_json='["AAPL","MSFT","GOOGL","AMZN","NVDA"]'
  echo "$symbols_json" | aws s3 cp - "s3://${S3_BUCKET_NAME}/config/symbols.json" \
    --region "$AWS_REGION" || {
    echo "ERROR: Failed to upload default symbols.json"
    exit 1
  }
  echo "  Uploaded default symbols.json to s3://${S3_BUCKET_NAME}/config/symbols.json"
}

register_mcp_task_def() {
  local task_def_file="/tmp/mcp-task-def.json"
  cat > "$task_def_file" <<EOF
{
  "family": "${PROJECT_PREFIX}-mcp-server",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "512",
  "memory": "1024",
  "executionRoleArn": "${MCP_EXECUTION_ROLE_ARN}",
  "taskRoleArn": "${MCP_TASK_ROLE_ARN}",
  "containerDefinitions": [
    {
      "name": "mcp-server",
      "image": "${ECR_MCP_URI}:latest",
      "essential": true,
      "portMappings": [
        {
          "containerPort": 8000,
          "protocol": "tcp"
        }
      ],
      "environment": [
        { "name": "AWS_DEFAULT_REGION", "value": "${AWS_REGION}" },
        { "name": "S3_BUCKET", "value": "${S3_BUCKET_NAME}" },
        { "name": "SCHWAB_TOKEN_PATH", "value": "${S3_BUCKET_NAME}/config/schwab_token.json" },
        { "name": "SCHWAB_CALLBACK_URL", "value": "https://127.0.0.1" }
      ],
      "secrets": [
        { "name": "SCHWAB_API_KEY", "valueFrom": "/trading-demo/schwab-api-key" },
        { "name": "SCHWAB_SECRET", "valueFrom": "/trading-demo/schwab-secret" },
        { "name": "SCHWAB_ACCOUNT_HASH", "valueFrom": "/trading-demo/schwab-account-hash" }
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group": "/ecs/${PROJECT_PREFIX}-mcp-server",
          "awslogs-region": "${AWS_REGION}",
          "awslogs-stream-prefix": "mcp"
        }
      }
    }
  ]
}
EOF

  aws ecs register-task-definition \
    --cli-input-json "file://${task_def_file}" \
    --region "$AWS_REGION" > /dev/null || {
    echo "ERROR: Failed to register MCP server task definition"
    exit 1
  }
  echo "  Registered: ${PROJECT_PREFIX}-mcp-server"
}

register_agent_task_def() {
  local task_def_file="/tmp/agent-task-def.json"
  cat > "$task_def_file" <<EOF
{
  "family": "${PROJECT_PREFIX}-agent",
  "networkMode": "awsvpc",
  "requiresCompatibilities": ["FARGATE"],
  "cpu": "512",
  "memory": "1024",
  "executionRoleArn": "${AGENT_EXECUTION_ROLE_ARN}",
  "taskRoleArn": "${AGENT_TASK_ROLE_ARN}",
  "containerDefinitions": [
    {
      "name": "agent",
      "image": "${ECR_AGENT_URI}:latest",
      "essential": true,
      "environment": [
        { "name": "AWS_DEFAULT_REGION", "value": "${AWS_REGION}" },
        { "name": "DYNAMODB_SNAPSHOTS_TABLE", "value": "${DYNAMODB_SNAPSHOTS_TABLE}" },
        { "name": "DYNAMODB_DECISIONS_TABLE", "value": "${DYNAMODB_DECISIONS_TABLE}" },
        { "name": "CLOUDMAP_NAMESPACE", "value": "trading.local" },
        { "name": "MCP_SERVICE_NAME", "value": "mcp-server" }
      ],
      "logConfiguration": {
        "logDriver": "awslogs",
        "options": {
          "awslogs-group": "/ecs/${PROJECT_PREFIX}-agent",
          "awslogs-region": "${AWS_REGION}",
          "awslogs-stream-prefix": "agent"
        }
      }
    }
  ]
}
EOF

  aws ecs register-task-definition \
    --cli-input-json "file://${task_def_file}" \
    --region "$AWS_REGION" > /dev/null || {
    echo "ERROR: Failed to register agent task definition"
    exit 1
  }
  echo "  Registered: ${PROJECT_PREFIX}-agent"
}

create_or_update_service() {
  local service_type="$1"
  local service_name="${PROJECT_PREFIX}-${service_type}"
  local task_def="${service_name}"
  local extra_args="${2:-}"

  # Check if service exists
  local status
  status=$(aws ecs describe-services \
    --cluster "$ECS_CLUSTER_ARN" \
    --services "$service_name" \
    --region "$AWS_REGION" \
    --query "services[0].status" \
    --output text 2>/dev/null) || status="MISSING"

  if [[ "$status" == "ACTIVE" ]]; then
    echo "  Service ${service_name} exists, updating with force-new-deployment..."
    aws ecs update-service \
      --cluster "$ECS_CLUSTER_ARN" \
      --service "$service_name" \
      --task-definition "$task_def" \
      --force-new-deployment \
      --region "$AWS_REGION" > /dev/null || {
      echo "ERROR: Failed to update ECS service ${service_name}"
      exit 1
    }
  else
    echo "  Creating service: ${service_name}..."
    # Convert comma-separated subnets to proper format
    local subnet_list="${SUBNET_IDS}"

    if [[ -n "$extra_args" ]]; then
      aws ecs create-service \
        --cluster "$ECS_CLUSTER_ARN" \
        --service-name "$service_name" \
        --task-definition "$task_def" \
        --desired-count 1 \
        --launch-type FARGATE \
        --network-configuration "awsvpcConfiguration={subnets=[${subnet_list}],securityGroups=[${SECURITY_GROUP_ID}],assignPublicIp=ENABLED}" \
        --service-registries "registryArn=${CLOUDMAP_SERVICE_ARN}" \
        --region "$AWS_REGION" > /dev/null || {
        echo "ERROR: Failed to create ECS service ${service_name}"
        exit 1
      }
    else
      aws ecs create-service \
        --cluster "$ECS_CLUSTER_ARN" \
        --service-name "$service_name" \
        --task-definition "$task_def" \
        --desired-count 1 \
        --launch-type FARGATE \
        --network-configuration "awsvpcConfiguration={subnets=[${subnet_list}],securityGroups=[${SECURITY_GROUP_ID}],assignPublicIp=ENABLED}" \
        --region "$AWS_REGION" > /dev/null || {
        echo "ERROR: Failed to create ECS service ${service_name}"
        exit 1
      }
    fi
  fi
}

wait_for_stabilization() {
  echo "  Waiting for ${PROJECT_PREFIX}-mcp-server to stabilize..."
  aws ecs wait services-stable \
    --cluster "$ECS_CLUSTER_ARN" \
    --services "${PROJECT_PREFIX}-mcp-server" \
    --region "$AWS_REGION" || {
    echo "ERROR: Service ${PROJECT_PREFIX}-mcp-server failed to stabilize"
    exit 1
  }

  echo "  Waiting for ${PROJECT_PREFIX}-agent to stabilize..."
  aws ecs wait services-stable \
    --cluster "$ECS_CLUSTER_ARN" \
    --services "${PROJECT_PREFIX}-agent" \
    --region "$AWS_REGION" || {
    echo "ERROR: Service ${PROJECT_PREFIX}-agent failed to stabilize"
    exit 1
  }
}

print_summary() {
  echo ""
  echo "============================================================"
  echo " Deployment Complete!"
  echo "============================================================"
  echo ""
  echo " Deployed Resources:"
  echo "   ECS Cluster:       ${ECS_CLUSTER_ARN}"
  echo "   MCP Server Image:  ${ECR_MCP_URI}:latest"
  echo "   Agent Image:       ${ECR_AGENT_URI}:latest"
  echo "   MCP Service:       ${PROJECT_PREFIX}-mcp-server"
  echo "   Agent Service:     ${PROJECT_PREFIX}-agent"
  echo "   Log Group (MCP):   /ecs/${PROJECT_PREFIX}-mcp-server"
  echo "   Log Group (Agent): /ecs/${PROJECT_PREFIX}-agent"
  echo "   S3 Bucket:         ${S3_BUCKET_NAME}"
  echo ""
  echo " Both services are running and stable."
  echo "============================================================"
}

# --- Main Execution ----------------------------------------------------------

echo "[1/9] Loading SSM parameters..."
load_ssm_params
echo "  All parameters loaded successfully."

echo ""
echo "[2/9] Authenticating Docker with ECR..."
ecr_login

echo ""
echo "[3/9] Building and pushing agent image..."
build_and_push "agent" "$ECR_AGENT_URI"

echo ""
echo "[4/9] Building and pushing MCP server image..."
build_and_push "mcp_server" "$ECR_MCP_URI"

echo ""
echo "[5/9] Creating CloudWatch log groups..."
create_log_group "agent"
create_log_group "mcp-server"

echo ""
echo "[6/9] Uploading default symbols configuration..."
upload_default_symbols

echo ""
echo "[7/9] Registering ECS task definitions..."
register_mcp_task_def
register_agent_task_def

echo ""
echo "[8/9] Creating or updating ECS services..."
create_or_update_service "mcp-server" "service-registry"
create_or_update_service "agent"

echo ""
echo "[9/9] Waiting for service stabilization..."
wait_for_stabilization

print_summary
