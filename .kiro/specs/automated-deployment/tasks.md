# Implementation Plan: Automated Deployment

## Overview

Create `scripts/deploy.sh` — a single bash script that automates the full container deployment pipeline (ECR login, Docker build/push, task definition registration, ECS service create/update). The script reads infrastructure references from SSM parameters stored by `bootstrap.sh`. A minor update to `bootstrap.sh` is needed to store two missing SSM parameters (`security-group-id` and `cloudmap-service-arn`) that the deploy script requires.

## Tasks

- [x] 1. Update bootstrap.sh to store missing SSM parameters
  - [x] 1.1 Add SSM put calls for security-group-id and cloudmap-service-arn
    - After the security group creation/lookup block, add `ssm_put "security-group-id" "$SG_ID"`
    - After the Cloud Map service registration block, retrieve the service ARN and add `ssm_put "cloudmap-service-arn" "$CLOUDMAP_SERVICE_ARN"`
    - The Cloud Map service ARN can be obtained via `aws servicediscovery list-services` filtered by namespace ID and service name
    - _Requirements: 8.3, 8.5, 9.3, 11.2_

- [x] 2. Create the deploy script (scripts/deploy.sh)
  - [x] 2.1 Implement scripts/deploy.sh with all deployment logic
    - Script header with `set -euo pipefail`, environment variable defaults (AWS_REGION, PROJECT_PREFIX), and validation of required vars (VPC_ID, SUBNET_IDS)
    - `ssm_get` helper function and `load_ssm_params` to retrieve all required SSM parameters (ecs-cluster-arn, ecr-agent-uri, ecr-mcp-uri, agent-execution-role-arn, agent-task-role-arn, mcp-execution-role-arn, mcp-task-role-arn, cloudmap-service-arn, security-group-id, dynamodb-snapshots-table, dynamodb-decisions-table, s3-bucket-name)
    - `ecr_login` function using `aws ecr get-login-password` piped to `docker login`
    - `build_and_push` function that builds from a directory, tags with ECR URI, and pushes
    - `create_log_group` function that creates CloudWatch log groups idempotently (suppress ResourceAlreadyExistsException)
    - `upload_default_symbols` function that checks S3 for `config/symbols.json` and uploads a default if missing
    - `register_mcp_task_def` function that registers ECS Fargate task definition with correct image, port mapping (8000), environment variables, secrets (SCHWAB_API_KEY, SCHWAB_SECRET, SCHWAB_ACCOUNT_HASH via SSM SecureString), execution role, task role, and awslogs log driver
    - `register_agent_task_def` function that registers ECS Fargate task definition with correct image, environment variables (DYNAMODB tables, CLOUDMAP_NAMESPACE, MCP_SERVICE_NAME, AWS_DEFAULT_REGION), execution role, task role, and awslogs log driver
    - `create_or_update_service` function that checks if ECS service exists (describe-services), creates with full network config if new, or updates with `--force-new-deployment` if existing. MCP server service includes `--service-registries` for Cloud Map; agent service does not.
    - `wait_for_stabilization` using `aws ecs wait services-stable`
    - `print_summary` showing deployed resources
    - Main execution flow calling functions in numbered steps with descriptive echo messages matching bootstrap.sh style
    - _Requirements: 1.1, 1.2, 2.1, 2.2, 2.3, 2.4, 3.1, 3.2, 3.3, 4.1, 4.2, 4.3, 5.1, 5.2, 5.3, 6.1, 6.2, 6.3, 6.4, 6.5, 6.6, 6.7, 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 8.1, 8.2, 8.3, 8.4, 8.5, 8.6, 9.1, 9.2, 9.3, 9.4, 9.5, 10.1, 10.2, 11.1, 11.2, 11.3, 12.1, 12.2, 12.3, 12.4, 13.1, 13.2, 13.3, 13.4_

- [x] 3. Verify scripts with syntax check
  - [x] 3.1 Run bash -n on both modified scripts
    - Run `bash -n scripts/deploy.sh` to verify no syntax errors
    - Run `bash -n scripts/bootstrap.sh` to verify the SSM additions didn't break anything
    - _Requirements: 13.1_

## Notes

- The deploy script is a single ~250-line bash file — all logic lives in one coherent script
- Task 1 is a small patch to bootstrap.sh (adding 2 SSM put calls plus a service ARN lookup)
- Task 2 is the main deliverable — the full deploy.sh implementation
- Task 3 is a quick validation that both scripts parse correctly
- The design document contains complete function implementations and JSON task definition structures to follow
- No property-based tests are applicable for bash scripts in this project's test framework

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["2.1"] },
    { "id": 2, "tasks": ["3.1"] }
  ]
}
```
