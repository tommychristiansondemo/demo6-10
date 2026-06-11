#!/usr/bin/env bash
# teardown.sh — Removes all AWS resources created by bootstrap.sh
# Safe to run even if some resources don't exist (handles not-found gracefully)
set -euo pipefail

###############################################################################
# Configuration (environment variables with defaults matching bootstrap.sh)
###############################################################################
AWS_REGION="${AWS_REGION:-us-east-1}"
PROJECT_PREFIX="${PROJECT_PREFIX:-trading-demo}"
ECS_CLUSTER_NAME="${ECS_CLUSTER_NAME:-${PROJECT_PREFIX}-cluster}"
ECR_AGENT_REPO="${ECR_AGENT_REPO:-${PROJECT_PREFIX}-agent}"
ECR_MCP_REPO="${ECR_MCP_REPO:-${PROJECT_PREFIX}-mcp-server}"
DYNAMODB_SNAPSHOTS_TABLE="${DYNAMODB_SNAPSHOTS_TABLE:-market_snapshots}"
DYNAMODB_DECISIONS_TABLE="${DYNAMODB_DECISIONS_TABLE:-trade_decisions}"
CLOUDMAP_NAMESPACE="${CLOUDMAP_NAMESPACE:-trading.local}"
S3_BUCKET="${S3_BUCKET:-${PROJECT_PREFIX}-bucket-${AWS_REGION}}"
AGENT_TASK_ROLE="${AGENT_TASK_ROLE:-${PROJECT_PREFIX}-agent-task-role}"
AGENT_EXECUTION_ROLE="${AGENT_EXECUTION_ROLE:-${PROJECT_PREFIX}-agent-execution-role}"
MCP_TASK_ROLE="${MCP_TASK_ROLE:-${PROJECT_PREFIX}-mcp-task-role}"
MCP_EXECUTION_ROLE="${MCP_EXECUTION_ROLE:-${PROJECT_PREFIX}-mcp-execution-role}"
SSM_PREFIX="${SSM_PREFIX:-/${PROJECT_PREFIX}/}"

###############################################################################
# Helpers
###############################################################################
log() { echo "[teardown] $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }
err() { echo "[teardown] ERROR: $*" >&2; }

# Run an AWS CLI command, suppressing ResourceNotFoundException / NoSuchEntity
# and similar "not found" errors. Returns 0 on success or not-found, 1 on other errors.
safe_aws() {
    local output
    if output=$(aws "$@" --region "$AWS_REGION" 2>&1); then
        return 0
    else
        if echo "$output" | grep -qiE "ResourceNotFoundException|NoSuchEntity|NotFoundException|ClusterNotFoundException|ServiceNotFoundException|RepositoryNotFoundException|ResourceNotFoundFault|NoSuchBucket|TableNotFoundException|NamespaceNotFound|ServiceNotFound|not found|does not exist|NotFound|NoSuchKey"; then
            log "Resource not found (skipped): $*"
            return 0
        else
            err "Command failed: aws $*"
            err "$output"
            return 1
        fi
    fi
}

###############################################################################
# 1. Delete ECS services and task definitions
###############################################################################
delete_ecs_resources() {
    log "=== Deleting ECS resources ==="

    # List and delete services in the cluster
    local services
    services=$(aws ecs list-services --cluster "$ECS_CLUSTER_NAME" --region "$AWS_REGION" 2>/dev/null | \
        python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join(data.get('serviceArns',[])))" 2>/dev/null || echo "")

    for svc_arn in $services; do
        log "Stopping ECS service: $svc_arn"
        aws ecs update-service --cluster "$ECS_CLUSTER_NAME" --service "$svc_arn" \
            --desired-count 0 --region "$AWS_REGION" >/dev/null 2>&1 || true
        aws ecs delete-service --cluster "$ECS_CLUSTER_NAME" --service "$svc_arn" \
            --force --region "$AWS_REGION" >/dev/null 2>&1 || true
    done

    # Deregister task definitions
    for family in "${PROJECT_PREFIX}-agent" "${PROJECT_PREFIX}-mcp-server"; do
        local task_defs
        task_defs=$(aws ecs list-task-definitions --family-prefix "$family" --region "$AWS_REGION" 2>/dev/null | \
            python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join(data.get('taskDefinitionArns',[])))" 2>/dev/null || echo "")
        for td_arn in $task_defs; do
            log "Deregistering task definition: $td_arn"
            aws ecs deregister-task-definition --task-definition "$td_arn" \
                --region "$AWS_REGION" >/dev/null 2>&1 || true
        done
    done

    # Delete the cluster
    log "Deleting ECS cluster: $ECS_CLUSTER_NAME"
    safe_aws ecs delete-cluster --cluster "$ECS_CLUSTER_NAME" || true
}

###############################################################################
# 2. Delete ECR repositories (with images)
###############################################################################
delete_ecr_repos() {
    log "=== Deleting ECR repositories ==="
    for repo in "$ECR_AGENT_REPO" "$ECR_MCP_REPO"; do
        log "Deleting ECR repository: $repo"
        safe_aws ecr delete-repository --repository-name "$repo" --force || true
    done
}

###############################################################################
# 3. Delete DynamoDB tables
###############################################################################
delete_dynamodb_tables() {
    log "=== Deleting DynamoDB tables ==="
    for table in "$DYNAMODB_SNAPSHOTS_TABLE" "$DYNAMODB_DECISIONS_TABLE"; do
        log "Deleting DynamoDB table: $table"
        safe_aws dynamodb delete-table --table-name "$table" || true
    done
}

###############################################################################
# 4. Delete Cloud Map service instances and namespace
###############################################################################
delete_cloudmap() {
    log "=== Deleting Cloud Map resources ==="

    # Find namespace ID
    local ns_id
    ns_id=$(aws servicediscovery list-namespaces --region "$AWS_REGION" 2>/dev/null | \
        python3 -c "
import sys, json
data = json.load(sys.stdin)
for ns in data.get('Namespaces', []):
    if ns.get('Name') == '${CLOUDMAP_NAMESPACE}':
        print(ns['Id'])
        break
" 2>/dev/null || echo "")

    if [ -z "$ns_id" ]; then
        log "Cloud Map namespace '$CLOUDMAP_NAMESPACE' not found (skipped)"
        return 0
    fi

    # Find and delete services in the namespace
    local services
    services=$(aws servicediscovery list-services --region "$AWS_REGION" \
        --filters "Name=NAMESPACE_ID,Values=$ns_id,Condition=EQ" 2>/dev/null | \
        python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join([s['Id'] for s in data.get('Services',[])]))" 2>/dev/null || echo "")

    for svc_id in $services; do
        # Deregister all instances in the service
        local instances
        instances=$(aws servicediscovery list-instances --service-id "$svc_id" --region "$AWS_REGION" 2>/dev/null | \
            python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join([i['Id'] for i in data.get('Instances',[])]))" 2>/dev/null || echo "")
        for inst_id in $instances; do
            log "Deregistering Cloud Map instance: $inst_id (service: $svc_id)"
            aws servicediscovery deregister-instance --service-id "$svc_id" \
                --instance-id "$inst_id" --region "$AWS_REGION" >/dev/null 2>&1 || true
        done

        log "Deleting Cloud Map service: $svc_id"
        aws servicediscovery delete-service --id "$svc_id" --region "$AWS_REGION" >/dev/null 2>&1 || true
    done

    # Delete the namespace
    log "Deleting Cloud Map namespace: $ns_id ($CLOUDMAP_NAMESPACE)"
    aws servicediscovery delete-namespace --id "$ns_id" --region "$AWS_REGION" >/dev/null 2>&1 || true
}

###############################################################################
# 5. Delete IAM roles and policies
###############################################################################
delete_iam_role() {
    local role_name="$1"
    log "Deleting IAM role: $role_name"

    # Detach managed policies
    local policies
    policies=$(aws iam list-attached-role-policies --role-name "$role_name" 2>/dev/null | \
        python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join([p['PolicyArn'] for p in data.get('AttachedPolicies',[])]))" 2>/dev/null || echo "")
    for policy_arn in $policies; do
        log "  Detaching policy: $policy_arn"
        aws iam detach-role-policy --role-name "$role_name" --policy-arn "$policy_arn" 2>/dev/null || true
    done

    # Delete inline policies
    local inline_policies
    inline_policies=$(aws iam list-role-policies --role-name "$role_name" 2>/dev/null | \
        python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join(data.get('PolicyNames',[])))" 2>/dev/null || echo "")
    for policy_name in $inline_policies; do
        log "  Deleting inline policy: $policy_name"
        aws iam delete-role-policy --role-name "$role_name" --policy-name "$policy_name" 2>/dev/null || true
    done

    # Delete instance profiles if attached
    local profiles
    profiles=$(aws iam list-instance-profiles-for-role --role-name "$role_name" 2>/dev/null | \
        python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join([p['InstanceProfileName'] for p in data.get('InstanceProfiles',[])]))" 2>/dev/null || echo "")
    for profile in $profiles; do
        aws iam remove-role-from-instance-profile --instance-profile-name "$profile" \
            --role-name "$role_name" 2>/dev/null || true
    done

    # Delete the role
    aws iam delete-role --role-name "$role_name" 2>/dev/null || true
}

delete_iam_resources() {
    log "=== Deleting IAM roles and policies ==="
    for role in "$AGENT_TASK_ROLE" "$AGENT_EXECUTION_ROLE" "$MCP_TASK_ROLE" "$MCP_EXECUTION_ROLE"; do
        delete_iam_role "$role"
    done
}

###############################################################################
# 6. Delete S3 bucket (empty first)
###############################################################################
delete_s3_bucket() {
    log "=== Deleting S3 bucket ==="

    # Check if bucket exists
    if ! aws s3api head-bucket --bucket "$S3_BUCKET" --region "$AWS_REGION" 2>/dev/null; then
        log "S3 bucket '$S3_BUCKET' not found (skipped)"
        return 0
    fi

    # Empty the bucket (including versioned objects)
    log "Emptying S3 bucket: $S3_BUCKET"
    aws s3 rm "s3://${S3_BUCKET}" --recursive --region "$AWS_REGION" 2>/dev/null || true

    # Delete versioned objects if versioning is enabled
    local versions
    versions=$(aws s3api list-object-versions --bucket "$S3_BUCKET" --region "$AWS_REGION" 2>/dev/null | \
        python3 -c "
import sys, json
data = json.load(sys.stdin)
objects = []
for v in data.get('Versions', []):
    objects.append({'Key': v['Key'], 'VersionId': v['VersionId']})
for d in data.get('DeleteMarkers', []):
    objects.append({'Key': d['Key'], 'VersionId': d['VersionId']})
if objects:
    print(json.dumps({'Objects': objects, 'Quiet': True}))
" 2>/dev/null || echo "")

    if [ -n "$versions" ] && [ "$versions" != "" ]; then
        echo "$versions" | aws s3api delete-objects --bucket "$S3_BUCKET" \
            --delete file:///dev/stdin --region "$AWS_REGION" >/dev/null 2>&1 || true
    fi

    # Delete the bucket
    log "Deleting S3 bucket: $S3_BUCKET"
    aws s3api delete-bucket --bucket "$S3_BUCKET" --region "$AWS_REGION" 2>/dev/null || true
}

###############################################################################
# 7. Delete SSM parameters
###############################################################################
delete_ssm_parameters() {
    log "=== Deleting SSM parameters ==="

    local params
    params=$(aws ssm get-parameters-by-path --path "$SSM_PREFIX" --recursive --region "$AWS_REGION" 2>/dev/null | \
        python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join([p['Name'] for p in data.get('Parameters',[])]))" 2>/dev/null || echo "")

    if [ -z "$params" ]; then
        log "No SSM parameters found under $SSM_PREFIX (skipped)"
        return 0
    fi

    for param in $params; do
        log "Deleting SSM parameter: $param"
        aws ssm delete-parameter --name "$param" --region "$AWS_REGION" 2>/dev/null || true
    done
}

###############################################################################
# 8. Delete security groups
###############################################################################
delete_security_groups() {
    log "=== Deleting security groups ==="

    local sgs
    sgs=$(aws ec2 describe-security-groups --region "$AWS_REGION" \
        --filters "Name=tag:Project,Values=${PROJECT_PREFIX}" 2>/dev/null | \
        python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join([sg['GroupId'] for sg in data.get('SecurityGroups',[]) if sg.get('GroupName') != 'default']))" 2>/dev/null || echo "")

    if [ -z "$sgs" ]; then
        log "No project security groups found (skipped)"
        return 0
    fi

    # First remove all ingress/egress rules referencing other SGs in the set
    for sg_id in $sgs; do
        log "Revoking rules for security group: $sg_id"
        aws ec2 revoke-security-group-ingress --group-id "$sg_id" \
            --security-group-rule-ids \
            $(aws ec2 describe-security-group-rules --filter "Name=group-id,Values=$sg_id" \
                --region "$AWS_REGION" 2>/dev/null | \
                python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join([r['SecurityGroupRuleId'] for r in data.get('SecurityGroupRules',[]) if not r.get('IsEgress',False)]))" 2>/dev/null || echo "") \
            --region "$AWS_REGION" 2>/dev/null || true
        aws ec2 revoke-security-group-egress --group-id "$sg_id" \
            --security-group-rule-ids \
            $(aws ec2 describe-security-group-rules --filter "Name=group-id,Values=$sg_id" \
                --region "$AWS_REGION" 2>/dev/null | \
                python3 -c "import sys,json; data=json.load(sys.stdin); print(' '.join([r['SecurityGroupRuleId'] for r in data.get('SecurityGroupRules',[]) if r.get('IsEgress',False)]))" 2>/dev/null || echo "") \
            --region "$AWS_REGION" 2>/dev/null || true
    done

    # Then delete the groups
    for sg_id in $sgs; do
        log "Deleting security group: $sg_id"
        aws ec2 delete-security-group --group-id "$sg_id" --region "$AWS_REGION" 2>/dev/null || true
    done
}

###############################################################################
# Main
###############################################################################
main() {
    log "Starting teardown of project: $PROJECT_PREFIX"
    log "Region: $AWS_REGION"
    log "============================================="

    # Order matters: delete dependent resources first
    delete_ecs_resources
    delete_ecr_repos
    delete_dynamodb_tables
    delete_cloudmap
    delete_s3_bucket
    delete_iam_resources
    delete_security_groups
    delete_ssm_parameters

    log "============================================="
    log "Teardown complete."
    log "Note: Some resources may take time to fully delete (e.g., Cloud Map namespaces)."
}

main "$@"
