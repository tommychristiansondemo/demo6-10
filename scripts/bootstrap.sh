#!/usr/bin/env bash
set -euo pipefail

###############################################################################
# bootstrap.sh — Provisions all AWS infrastructure for the algorithmic trading demo
#
# Environment variables (required):
#   AWS_REGION       — AWS region (default: us-east-1)
#   VPC_ID           — VPC ID for ECS tasks and security groups
#   SUBNET_IDS       — Comma-separated private subnet IDs
#
# Environment variables (optional):
#   PROJECT_PREFIX   — Resource name prefix (default: trading-demo)
#   S3_BUCKET_NAME   — Override for S3 bucket name (default: ${PROJECT_PREFIX}-${ACCOUNT_ID})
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

ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text --region "$AWS_REGION")
S3_BUCKET_NAME="${S3_BUCKET_NAME:-${PROJECT_PREFIX}-${ACCOUNT_ID}}"

ECS_CLUSTER_NAME="${PROJECT_PREFIX}-cluster"
ECR_AGENT_REPO="${PROJECT_PREFIX}-agent"
ECR_MCP_REPO="${PROJECT_PREFIX}-mcp-server"
CLOUDMAP_NAMESPACE="trading.local"
CLOUDMAP_SERVICE="mcp-server"
DYNAMODB_SNAPSHOTS_TABLE="market_snapshots"
DYNAMODB_DECISIONS_TABLE="trade_decisions"
AGENT_TASK_ROLE="${PROJECT_PREFIX}-agent-task-role"
AGENT_EXECUTION_ROLE="${PROJECT_PREFIX}-agent-execution-role"
MCP_TASK_ROLE="${PROJECT_PREFIX}-mcp-task-role"
MCP_EXECUTION_ROLE="${PROJECT_PREFIX}-mcp-execution-role"
SECURITY_GROUP_NAME="${PROJECT_PREFIX}-mcp-sg"

SSM_PREFIX="/${PROJECT_PREFIX}"

echo "============================================================"
echo " Algorithmic Trading Demo — Bootstrap"
echo "============================================================"
echo " Region:      ${AWS_REGION}"
echo " VPC:         ${VPC_ID}"
echo " Subnets:     ${SUBNET_IDS}"
echo " Prefix:      ${PROJECT_PREFIX}"
echo " Account:     ${ACCOUNT_ID}"
echo "============================================================"
echo ""

# --- Helper functions --------------------------------------------------------

ssm_put() {
  local name="$1" value="$2"
  aws ssm put-parameter \
    --name "${SSM_PREFIX}/${name}" \
    --value "$value" \
    --type String \
    --overwrite \
    --region "$AWS_REGION" > /dev/null
  echo "  SSM: ${SSM_PREFIX}/${name} = ${value}"
}

resource_exists() {
  # Returns 0 if the command succeeds (resource exists), 1 otherwise
  "$@" > /dev/null 2>&1
}

# --- ECS Cluster -------------------------------------------------------------
echo "[1/10] ECS Cluster: ${ECS_CLUSTER_NAME}"
if resource_exists aws ecs describe-clusters --clusters "$ECS_CLUSTER_NAME" --region "$AWS_REGION" --query "clusters[?status=='ACTIVE'].clusterName" --output text | grep -q "$ECS_CLUSTER_NAME"; then
  echo "  Already exists, skipping."
else
  ECS_CLUSTER_ARN=$(aws ecs create-cluster \
    --cluster-name "$ECS_CLUSTER_NAME" \
    --region "$AWS_REGION" \
    --query "cluster.clusterArn" \
    --output text) || { echo "ERROR: Failed to create ECS cluster"; exit 1; }
  echo "  Created: ${ECS_CLUSTER_ARN}"
fi
ECS_CLUSTER_ARN=$(aws ecs describe-clusters --clusters "$ECS_CLUSTER_NAME" --region "$AWS_REGION" --query "clusters[0].clusterArn" --output text)
ssm_put "ecs-cluster-arn" "$ECS_CLUSTER_ARN"

# --- ECR Repositories --------------------------------------------------------
echo ""
echo "[2/10] ECR Repository: ${ECR_AGENT_REPO}"
if resource_exists aws ecr describe-repositories --repository-names "$ECR_AGENT_REPO" --region "$AWS_REGION"; then
  echo "  Already exists, skipping."
else
  aws ecr create-repository \
    --repository-name "$ECR_AGENT_REPO" \
    --region "$AWS_REGION" > /dev/null || { echo "ERROR: Failed to create ECR repo ${ECR_AGENT_REPO}"; exit 1; }
  echo "  Created."
fi
ECR_AGENT_URI=$(aws ecr describe-repositories --repository-names "$ECR_AGENT_REPO" --region "$AWS_REGION" --query "repositories[0].repositoryUri" --output text)
ssm_put "ecr-agent-uri" "$ECR_AGENT_URI"

echo ""
echo "[3/10] ECR Repository: ${ECR_MCP_REPO}"
if resource_exists aws ecr describe-repositories --repository-names "$ECR_MCP_REPO" --region "$AWS_REGION"; then
  echo "  Already exists, skipping."
else
  aws ecr create-repository \
    --repository-name "$ECR_MCP_REPO" \
    --region "$AWS_REGION" > /dev/null || { echo "ERROR: Failed to create ECR repo ${ECR_MCP_REPO}"; exit 1; }
  echo "  Created."
fi
ECR_MCP_URI=$(aws ecr describe-repositories --repository-names "$ECR_MCP_REPO" --region "$AWS_REGION" --query "repositories[0].repositoryUri" --output text)
ssm_put "ecr-mcp-uri" "$ECR_MCP_URI"

# --- IAM Roles ---------------------------------------------------------------
create_iam_role() {
  local role_name="$1"
  local trust_policy="$2"
  local description="$3"

  if resource_exists aws iam get-role --role-name "$role_name"; then
    echo "  Already exists, skipping." >&2
  else
    aws iam create-role \
      --role-name "$role_name" \
      --assume-role-policy-document "$trust_policy" \
      --description "$description" > /dev/null || { echo "ERROR: Failed to create IAM role ${role_name}"; exit 1; }
    echo "  Created." >&2
  fi
  aws iam get-role --role-name "$role_name" --query "Role.Arn" --output text
}

ECS_TRUST_POLICY=$(cat <<'EOF'
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": { "Service": "ecs-tasks.amazonaws.com" },
      "Action": "sts:AssumeRole"
    }
  ]
}
EOF
)

# Agent Execution Role
echo ""
echo "[4/10] IAM Role: ${AGENT_EXECUTION_ROLE}"
AGENT_EXECUTION_ROLE_ARN=$(create_iam_role "$AGENT_EXECUTION_ROLE" "$ECS_TRUST_POLICY" "ECS task execution role for trading agent")

# Attach managed policies for execution role
aws iam attach-role-policy --role-name "$AGENT_EXECUTION_ROLE" \
  --policy-arn "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy" 2>/dev/null || true
aws iam attach-role-policy --role-name "$AGENT_EXECUTION_ROLE" \
  --policy-arn "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess" 2>/dev/null || true
ssm_put "agent-execution-role-arn" "$AGENT_EXECUTION_ROLE_ARN"

# MCP Execution Role
echo ""
echo "[5/10] IAM Role: ${MCP_EXECUTION_ROLE}"
MCP_EXECUTION_ROLE_ARN=$(create_iam_role "$MCP_EXECUTION_ROLE" "$ECS_TRUST_POLICY" "ECS task execution role for MCP server")

aws iam attach-role-policy --role-name "$MCP_EXECUTION_ROLE" \
  --policy-arn "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy" 2>/dev/null || true
aws iam attach-role-policy --role-name "$MCP_EXECUTION_ROLE" \
  --policy-arn "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess" 2>/dev/null || true
ssm_put "mcp-execution-role-arn" "$MCP_EXECUTION_ROLE_ARN"

# Agent Task Role
echo ""
echo "[6/10] IAM Role: ${AGENT_TASK_ROLE}"
AGENT_TASK_ROLE_ARN=$(create_iam_role "$AGENT_TASK_ROLE" "$ECS_TRUST_POLICY" "Task role for trading agent container")

AGENT_TASK_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "dynamodb:PutItem",
        "dynamodb:BatchWriteItem",
        "dynamodb:GetItem",
        "dynamodb:Query"
      ],
      "Resource": [
        "arn:aws:dynamodb:${AWS_REGION}:${ACCOUNT_ID}:table/${DYNAMODB_SNAPSHOTS_TABLE}",
        "arn:aws:dynamodb:${AWS_REGION}:${ACCOUNT_ID}:table/${DYNAMODB_DECISIONS_TABLE}"
      ]
    },
    {
      "Effect": "Allow",
      "Action": [
        "bedrock:InvokeModel",
        "bedrock:InvokeModelWithResponseStream"
      ],
      "Resource": "arn:aws:bedrock:${AWS_REGION}::foundation-model/*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject"
      ],
      "Resource": "arn:aws:s3:::${S3_BUCKET_NAME}/*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "servicediscovery:DiscoverInstances"
      ],
      "Resource": "*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ],
      "Resource": "*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "xray:PutTraceSegments",
        "xray:PutTelemetryRecords"
      ],
      "Resource": "*"
    }
  ]
}
EOF
)

AGENT_POLICY_NAME="${PROJECT_PREFIX}-agent-task-policy"
if aws iam get-role-policy --role-name "$AGENT_TASK_ROLE" --policy-name "$AGENT_POLICY_NAME" > /dev/null 2>&1; then
  echo "  Policy already attached, updating."
fi
aws iam put-role-policy \
  --role-name "$AGENT_TASK_ROLE" \
  --policy-name "$AGENT_POLICY_NAME" \
  --policy-document "$AGENT_TASK_POLICY" || { echo "ERROR: Failed to attach agent task policy"; exit 1; }
ssm_put "agent-task-role-arn" "$AGENT_TASK_ROLE_ARN"

# MCP Task Role
echo ""
echo "[7/10] IAM Role: ${MCP_TASK_ROLE}"
MCP_TASK_ROLE_ARN=$(create_iam_role "$MCP_TASK_ROLE" "$ECS_TRUST_POLICY" "Task role for MCP server container")

MCP_TASK_POLICY=$(cat <<EOF
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject"
      ],
      "Resource": "arn:aws:s3:::${S3_BUCKET_NAME}/*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "s3:ListBucket"
      ],
      "Resource": "arn:aws:s3:::${S3_BUCKET_NAME}"
    },
    {
      "Effect": "Allow",
      "Action": [
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ],
      "Resource": "*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "xray:PutTraceSegments",
        "xray:PutTelemetryRecords"
      ],
      "Resource": "*"
    }
  ]
}
EOF
)

MCP_POLICY_NAME="${PROJECT_PREFIX}-mcp-task-policy"
if aws iam get-role-policy --role-name "$MCP_TASK_ROLE" --policy-name "$MCP_POLICY_NAME" > /dev/null 2>&1; then
  echo "  Policy already attached, updating."
fi
aws iam put-role-policy \
  --role-name "$MCP_TASK_ROLE" \
  --policy-name "$MCP_POLICY_NAME" \
  --policy-document "$MCP_TASK_POLICY" || { echo "ERROR: Failed to attach MCP task policy"; exit 1; }
ssm_put "mcp-task-role-arn" "$MCP_TASK_ROLE_ARN"

# --- Cloud Map Namespace -----------------------------------------------------
echo ""
echo "[8/10] Cloud Map Namespace: ${CLOUDMAP_NAMESPACE}"

NAMESPACE_ID=""
EXISTING_NS=$(aws servicediscovery list-namespaces \
  --region "$AWS_REGION" \
  --filters "Name=NAME,Values=${CLOUDMAP_NAMESPACE},Condition=EQ" \
  --query "Namespaces[0].Id" --output text 2>/dev/null || echo "None")

if [[ "$EXISTING_NS" != "None" && -n "$EXISTING_NS" ]]; then
  NAMESPACE_ID="$EXISTING_NS"
  echo "  Already exists: ${NAMESPACE_ID}, skipping."
else
  OPERATION_ID=$(aws servicediscovery create-http-namespace \
    --name "$CLOUDMAP_NAMESPACE" \
    --region "$AWS_REGION" \
    --query "OperationId" --output text) || { echo "ERROR: Failed to create Cloud Map namespace"; exit 1; }

  echo "  Waiting for namespace creation..."
  for i in $(seq 1 30); do
    STATUS=$(aws servicediscovery get-operation \
      --operation-id "$OPERATION_ID" \
      --region "$AWS_REGION" \
      --query "Operation.Status" --output text 2>/dev/null || echo "PENDING")
    if [[ "$STATUS" == "SUCCESS" ]]; then
      break
    elif [[ "$STATUS" == "FAIL" ]]; then
      echo "ERROR: Cloud Map namespace creation failed"
      exit 1
    fi
    sleep 2
  done

  NAMESPACE_ID=$(aws servicediscovery list-namespaces \
    --region "$AWS_REGION" \
    --filters "Name=NAME,Values=${CLOUDMAP_NAMESPACE},Condition=EQ" \
    --query "Namespaces[0].Id" --output text)
  echo "  Created: ${NAMESPACE_ID}"
fi
ssm_put "cloudmap-namespace-id" "$NAMESPACE_ID"

# Register Cloud Map service
echo "  Registering service: ${CLOUDMAP_SERVICE}"
EXISTING_SVC=$(aws servicediscovery list-services \
  --region "$AWS_REGION" \
  --filters "Name=NAMESPACE_ID,Values=${NAMESPACE_ID},Condition=EQ" \
  --query "Services[?Name=='${CLOUDMAP_SERVICE}'].Id" --output text 2>/dev/null || echo "")

if [[ -n "$EXISTING_SVC" ]]; then
  echo "  Service already registered, skipping."
else
  aws servicediscovery create-service \
    --name "$CLOUDMAP_SERVICE" \
    --namespace-id "$NAMESPACE_ID" \
    --region "$AWS_REGION" > /dev/null || { echo "ERROR: Failed to register Cloud Map service"; exit 1; }
  echo "  Service registered."
fi

CLOUDMAP_SERVICE_ARN=$(aws servicediscovery list-services \
  --region "$AWS_REGION" \
  --filters "Name=NAMESPACE_ID,Values=${NAMESPACE_ID},Condition=EQ" \
  --query "Services[?Name=='${CLOUDMAP_SERVICE}'].Arn" --output text)
ssm_put "cloudmap-service-arn" "$CLOUDMAP_SERVICE_ARN"

# --- DynamoDB Tables ---------------------------------------------------------
echo ""
echo "[9/10] DynamoDB Tables"

create_dynamodb_table() {
  local table_name="$1"
  local pk_name="$2"
  local sk_name="$3"

  echo "  Table: ${table_name}"
  if resource_exists aws dynamodb describe-table --table-name "$table_name" --region "$AWS_REGION"; then
    echo "    Already exists, skipping."
  else
    aws dynamodb create-table \
      --table-name "$table_name" \
      --attribute-definitions \
        "AttributeName=${pk_name},AttributeType=S" \
        "AttributeName=${sk_name},AttributeType=S" \
      --key-schema \
        "AttributeName=${pk_name},KeyType=HASH" \
        "AttributeName=${sk_name},KeyType=RANGE" \
      --billing-mode PAY_PER_REQUEST \
      --region "$AWS_REGION" > /dev/null || { echo "ERROR: Failed to create DynamoDB table ${table_name}"; exit 1; }
    echo "    Created (on-demand billing)."
  fi
}

create_dynamodb_table "$DYNAMODB_SNAPSHOTS_TABLE" "symbol" "timestamp"
ssm_put "dynamodb-snapshots-table" "$DYNAMODB_SNAPSHOTS_TABLE"

create_dynamodb_table "$DYNAMODB_DECISIONS_TABLE" "session_id" "timestamp"
ssm_put "dynamodb-decisions-table" "$DYNAMODB_DECISIONS_TABLE"

# --- S3 Bucket ---------------------------------------------------------------
echo ""
echo "[10/10] S3 Bucket: ${S3_BUCKET_NAME}"
if resource_exists aws s3api head-bucket --bucket "$S3_BUCKET_NAME" --region "$AWS_REGION"; then
  echo "  Already exists, skipping."
else
  if [[ "$AWS_REGION" == "us-east-1" ]]; then
    aws s3api create-bucket \
      --bucket "$S3_BUCKET_NAME" \
      --region "$AWS_REGION" > /dev/null || { echo "ERROR: Failed to create S3 bucket"; exit 1; }
  else
    aws s3api create-bucket \
      --bucket "$S3_BUCKET_NAME" \
      --region "$AWS_REGION" \
      --create-bucket-configuration "LocationConstraint=${AWS_REGION}" > /dev/null || { echo "ERROR: Failed to create S3 bucket"; exit 1; }
  fi
  echo "  Created."
fi
ssm_put "s3-bucket-name" "$S3_BUCKET_NAME"

# --- Security Group ----------------------------------------------------------
echo ""
echo "[Bonus] Security Group: ${SECURITY_GROUP_NAME}"
EXISTING_SG=$(aws ec2 describe-security-groups \
  --filters "Name=group-name,Values=${SECURITY_GROUP_NAME}" "Name=vpc-id,Values=${VPC_ID}" \
  --region "$AWS_REGION" \
  --query "SecurityGroups[0].GroupId" --output text 2>/dev/null || echo "None")

if [[ "$EXISTING_SG" != "None" && -n "$EXISTING_SG" ]]; then
  echo "  Already exists: ${EXISTING_SG}, skipping."
  SG_ID="$EXISTING_SG"
else
  SG_ID=$(aws ec2 create-security-group \
    --group-name "$SECURITY_GROUP_NAME" \
    --description "Allow inbound on port 8000 from within VPC for MCP server" \
    --vpc-id "$VPC_ID" \
    --region "$AWS_REGION" \
    --query "GroupId" --output text) || { echo "ERROR: Failed to create security group"; exit 1; }

  # Get VPC CIDR for inbound rule
  VPC_CIDR=$(aws ec2 describe-vpcs --vpc-ids "$VPC_ID" --region "$AWS_REGION" \
    --query "Vpcs[0].CidrBlock" --output text)

  aws ec2 authorize-security-group-ingress \
    --group-id "$SG_ID" \
    --protocol tcp \
    --port 8000 \
    --cidr "$VPC_CIDR" \
    --region "$AWS_REGION" > /dev/null 2>&1 || true

  echo "  Created: ${SG_ID} (inbound TCP 8000 from ${VPC_CIDR})"
fi
ssm_put "security-group-id" "$SG_ID"

# --- Summary -----------------------------------------------------------------
echo ""
echo "============================================================"
echo " Bootstrap Complete!"
echo "============================================================"
echo ""
echo " Resources Created/Verified:"
echo "   ECS Cluster:       ${ECS_CLUSTER_ARN}"
echo "   ECR Agent:         ${ECR_AGENT_URI}"
echo "   ECR MCP:           ${ECR_MCP_URI}"
echo "   Agent Exec Role:   ${AGENT_EXECUTION_ROLE_ARN}"
echo "   Agent Task Role:   ${AGENT_TASK_ROLE_ARN}"
echo "   MCP Exec Role:     ${MCP_EXECUTION_ROLE_ARN}"
echo "   MCP Task Role:     ${MCP_TASK_ROLE_ARN}"
echo "   Cloud Map NS:      ${NAMESPACE_ID}"
echo "   DynamoDB Snap:     ${DYNAMODB_SNAPSHOTS_TABLE}"
echo "   DynamoDB Decide:   ${DYNAMODB_DECISIONS_TABLE}"
echo "   S3 Bucket:         ${S3_BUCKET_NAME}"
echo "   Security Group:    ${SG_ID}"
echo ""
echo " SSM Parameters stored under: ${SSM_PREFIX}/"
echo ""
echo "============================================================"
echo " PRE-FLIGHT CHECKLIST"
echo "============================================================"
echo ""
echo " 1. Run the OAuth token script:"
echo "      ./scripts/get_schwab_token.sh"
echo ""
echo " 2. Build and push container images to ECR:"
echo "      aws ecr get-login-password --region ${AWS_REGION} | docker login --username AWS --password-stdin ${ECR_AGENT_URI%%/*}"
echo ""
echo "      docker build -t ${ECR_AGENT_REPO} ./agent"
echo "      docker tag ${ECR_AGENT_REPO}:latest ${ECR_AGENT_URI}:latest"
echo "      docker push ${ECR_AGENT_URI}:latest"
echo ""
echo "      docker build -t ${ECR_MCP_REPO} ./mcp_server"
echo "      docker tag ${ECR_MCP_REPO}:latest ${ECR_MCP_URI}:latest"
echo "      docker push ${ECR_MCP_URI}:latest"
echo ""
echo " 3. Upload symbols.json to S3:"
echo "      aws s3 cp symbols.json s3://${S3_BUCKET_NAME}/config/symbols.json"
echo ""
echo "============================================================"
