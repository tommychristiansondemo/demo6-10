# Requirements Document

## Introduction

This feature adds an automated deployment script (`scripts/deploy.sh`) to the algorithmic trading demo. The script builds Docker images, pushes them to ECR, uploads default configuration to S3, registers ECS Fargate task definitions, and creates or updates ECS services so that both the trading agent and MCP server containers run on the provisioned cluster. The script reads all infrastructure references from SSM parameters stored by `bootstrap.sh` and is idempotent (safe to re-run).

## Glossary

- **Deploy_Script**: The bash script at `scripts/deploy.sh` that automates the full container deployment pipeline
- **ECR**: Amazon Elastic Container Registry, used to store Docker images
- **ECS_Service**: An Amazon ECS Fargate service that runs and maintains desired task count
- **Task_Definition**: An ECS task definition that describes how a container should be launched (image, env vars, IAM roles, log config, port mappings)
- **SSM_Parameters**: AWS Systems Manager Parameter Store entries under `/trading-demo/` created by `bootstrap.sh`
- **Cloud_Map**: AWS Cloud Map service discovery used by the agent to locate the MCP server
- **CloudWatch_Log_Group**: An AWS CloudWatch Logs log group used to collect container stdout/stderr
- **Symbols_File**: A JSON file (`config/symbols.json`) stored in S3 that lists stock symbols to trade

## Requirements

### Requirement 1: ECR Authentication

**User Story:** As a developer, I want the deploy script to authenticate Docker with ECR automatically, so that I do not need to run login commands manually.

#### Acceptance Criteria

1. WHEN the Deploy_Script is executed, THE Deploy_Script SHALL authenticate the local Docker daemon with the ECR registry for the configured AWS region using `aws ecr get-login-password`.
2. IF ECR authentication fails, THEN THE Deploy_Script SHALL exit with a non-zero status code and print an error message indicating the authentication failure.

### Requirement 2: Docker Image Build

**User Story:** As a developer, I want the deploy script to build Docker images for both containers, so that the latest code is always packaged for deployment.

#### Acceptance Criteria

1. WHEN ECR authentication succeeds, THE Deploy_Script SHALL build a Docker image from the `agent/` directory using the agent Dockerfile.
2. WHEN ECR authentication succeeds, THE Deploy_Script SHALL build a Docker image from the `mcp_server/` directory using the MCP server Dockerfile.
3. THE Deploy_Script SHALL tag each built image with the `latest` tag and the full ECR repository URI retrieved from SSM_Parameters.
4. IF a Docker image build fails, THEN THE Deploy_Script SHALL exit with a non-zero status code and print an error message identifying which image failed.

### Requirement 3: Docker Image Push

**User Story:** As a developer, I want the deploy script to push built images to ECR, so that ECS can pull them when launching tasks.

#### Acceptance Criteria

1. WHEN Docker images are built and tagged, THE Deploy_Script SHALL push the agent image to the ECR repository URI stored in SSM parameter `/trading-demo/ecr-agent-uri`.
2. WHEN Docker images are built and tagged, THE Deploy_Script SHALL push the MCP server image to the ECR repository URI stored in SSM parameter `/trading-demo/ecr-mcp-uri`.
3. IF a Docker image push fails, THEN THE Deploy_Script SHALL exit with a non-zero status code and print an error message identifying which push failed.

### Requirement 4: Default Symbols File Upload

**User Story:** As a developer, I want a default symbols file to be uploaded to S3 if one does not already exist, so that the system has a valid configuration on first deploy.

#### Acceptance Criteria

1. WHEN the Deploy_Script runs, THE Deploy_Script SHALL check whether `config/symbols.json` exists in the S3 bucket identified by SSM parameter `/trading-demo/s3-bucket-name`.
2. IF `config/symbols.json` does not exist in S3, THEN THE Deploy_Script SHALL upload a default symbols JSON file to `s3://<bucket>/config/symbols.json`.
3. WHILE `config/symbols.json` already exists in S3, THE Deploy_Script SHALL skip the upload and leave the existing file unchanged.

### Requirement 5: CloudWatch Log Group Creation

**User Story:** As a developer, I want CloudWatch log groups created automatically, so that container logs are captured without manual setup.

#### Acceptance Criteria

1. WHEN the Deploy_Script runs, THE Deploy_Script SHALL create a CloudWatch log group for the trading agent container if the log group does not already exist.
2. WHEN the Deploy_Script runs, THE Deploy_Script SHALL create a CloudWatch log group for the MCP server container if the log group does not already exist.
3. THE Deploy_Script SHALL use a log group naming convention consistent with the project prefix (e.g., `/ecs/trading-demo-agent` and `/ecs/trading-demo-mcp-server`).

### Requirement 6: MCP Server Task Definition Registration

**User Story:** As a developer, I want the MCP server task definition registered with correct configuration, so that the container launches with all required environment variables and networking.

#### Acceptance Criteria

1. WHEN the Deploy_Script runs, THE Deploy_Script SHALL register an ECS Fargate task definition for the MCP server using the Fargate launch type with `awsvpc` network mode.
2. THE Task_Definition for the MCP server SHALL specify the container image URI from SSM parameter `/trading-demo/ecr-mcp-uri` with the `latest` tag.
3. THE Task_Definition for the MCP server SHALL include environment variables: SCHWAB_TOKEN_PATH, SCHWAB_API_KEY, SCHWAB_SECRET, SCHWAB_CALLBACK_URL, SCHWAB_ACCOUNT_HASH, S3_BUCKET, and AWS_DEFAULT_REGION.
4. THE Task_Definition for the MCP server SHALL use the execution role ARN from SSM parameter `/trading-demo/mcp-execution-role-arn`.
5. THE Task_Definition for the MCP server SHALL use the task role ARN from SSM parameter `/trading-demo/mcp-task-role-arn`.
6. THE Task_Definition for the MCP server SHALL configure a port mapping for container port 8000.
7. THE Task_Definition for the MCP server SHALL configure CloudWatch Logs as the log driver with the MCP server log group.

### Requirement 7: Agent Task Definition Registration

**User Story:** As a developer, I want the agent task definition registered with correct configuration, so that the trading agent launches with all required environment variables.

#### Acceptance Criteria

1. WHEN the Deploy_Script runs, THE Deploy_Script SHALL register an ECS Fargate task definition for the trading agent using the Fargate launch type with `awsvpc` network mode.
2. THE Task_Definition for the agent SHALL specify the container image URI from SSM parameter `/trading-demo/ecr-agent-uri` with the `latest` tag.
3. THE Task_Definition for the agent SHALL include environment variables: DYNAMODB_SNAPSHOTS_TABLE, DYNAMODB_DECISIONS_TABLE, CLOUDMAP_NAMESPACE, MCP_SERVICE_NAME, and AWS_DEFAULT_REGION.
4. THE Task_Definition for the agent SHALL use the execution role ARN from SSM parameter `/trading-demo/agent-execution-role-arn`.
5. THE Task_Definition for the agent SHALL use the task role ARN from SSM parameter `/trading-demo/agent-task-role-arn`.
6. THE Task_Definition for the agent SHALL configure CloudWatch Logs as the log driver with the agent log group.

### Requirement 8: MCP Server ECS Service with Service Discovery

**User Story:** As a developer, I want the MCP server to run as an ECS service registered with Cloud Map, so that the trading agent can discover it via service discovery.

#### Acceptance Criteria

1. WHEN the Deploy_Script runs and the MCP server ECS service does not exist, THE Deploy_Script SHALL create a new ECS Fargate service for the MCP server on the cluster identified by SSM parameter `/trading-demo/ecs-cluster-arn`.
2. WHEN the Deploy_Script runs and the MCP server ECS service already exists, THE Deploy_Script SHALL update the existing service to use the latest task definition revision.
3. THE ECS_Service for the MCP server SHALL use the security group provisioned by bootstrap.sh for network configuration.
4. THE ECS_Service for the MCP server SHALL use the subnet IDs from the SUBNET_IDS environment variable for network configuration.
5. THE ECS_Service for the MCP server SHALL register with the Cloud Map service identified by SSM parameter `/trading-demo/cloudmap-namespace-id` for service discovery.
6. THE ECS_Service for the MCP server SHALL assign a public IP address set to DISABLED.

### Requirement 9: Agent ECS Service

**User Story:** As a developer, I want the trading agent to run as an ECS service, so that it is continuously running and automatically restarted on failure.

#### Acceptance Criteria

1. WHEN the Deploy_Script runs and the agent ECS service does not exist, THE Deploy_Script SHALL create a new ECS Fargate service for the trading agent on the cluster identified by SSM parameter `/trading-demo/ecs-cluster-arn`.
2. WHEN the Deploy_Script runs and the agent ECS service already exists, THE Deploy_Script SHALL update the existing service to use the latest task definition revision.
3. THE ECS_Service for the agent SHALL use the security group provisioned by bootstrap.sh for network configuration.
4. THE ECS_Service for the agent SHALL use the subnet IDs from the SUBNET_IDS environment variable for network configuration.
5. THE ECS_Service for the agent SHALL assign a public IP address set to DISABLED.

### Requirement 10: Service Stabilization

**User Story:** As a developer, I want the deploy script to wait for services to stabilize, so that I know whether the deployment succeeded before the script exits.

#### Acceptance Criteria

1. WHEN ECS services are created or updated, THE Deploy_Script SHALL wait for both services to reach a steady state using `aws ecs wait services-stable`.
2. IF a service does not stabilize within the ECS default timeout, THEN THE Deploy_Script SHALL exit with a non-zero status code and print a message indicating which service failed to stabilize.

### Requirement 11: SSM Parameter Retrieval

**User Story:** As a developer, I want the deploy script to read all infrastructure references from SSM, so that the script does not contain hardcoded resource identifiers.

#### Acceptance Criteria

1. WHEN the Deploy_Script starts, THE Deploy_Script SHALL retrieve infrastructure resource identifiers from SSM_Parameters stored under the `/trading-demo/` prefix.
2. THE Deploy_Script SHALL retrieve at minimum: `ecs-cluster-arn`, `ecr-agent-uri`, `ecr-mcp-uri`, `agent-execution-role-arn`, `agent-task-role-arn`, `mcp-execution-role-arn`, `mcp-task-role-arn`, `cloudmap-namespace-id`, `dynamodb-snapshots-table`, `dynamodb-decisions-table`, and `s3-bucket-name`.
3. IF any required SSM parameter is missing or empty, THEN THE Deploy_Script SHALL exit with a non-zero status code and print an error message identifying the missing parameter.

### Requirement 12: Idempotency

**User Story:** As a developer, I want the deploy script to be safe to run multiple times, so that I can re-deploy without side effects or resource duplication.

#### Acceptance Criteria

1. THE Deploy_Script SHALL be idempotent such that running the script multiple times produces the same end state as running it once.
2. WHEN a CloudWatch log group already exists, THE Deploy_Script SHALL skip creation without error.
3. WHEN an ECS service already exists, THE Deploy_Script SHALL update the service rather than attempting to create a duplicate.
4. WHEN `config/symbols.json` already exists in S3, THE Deploy_Script SHALL skip the upload.

### Requirement 13: Script Consistency

**User Story:** As an instructor, I want the deploy script to follow the same conventions as bootstrap.sh and teardown.sh, so that students see a consistent codebase.

#### Acceptance Criteria

1. THE Deploy_Script SHALL be a bash script using `set -euo pipefail` for strict error handling.
2. THE Deploy_Script SHALL accept the same environment variables as bootstrap.sh: AWS_REGION (default: us-east-1), PROJECT_PREFIX (default: trading-demo), VPC_ID, and SUBNET_IDS.
3. THE Deploy_Script SHALL print numbered progress steps with descriptive messages consistent with the style in bootstrap.sh.
4. THE Deploy_Script SHALL print a summary of deployed resources upon successful completion.
