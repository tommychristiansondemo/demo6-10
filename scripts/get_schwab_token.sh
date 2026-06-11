#!/usr/bin/env bash
# get_schwab_token.sh - OAuth token generation for Schwab API
#
# Reads SCHWAB_API_KEY, SCHWAB_SECRET, SCHWAB_CALLBACK_URL from .env file,
# launches Firefox with the Schwab OAuth authorization URL, exchanges the
# redirect URL for a token via schwab-py, uploads the token to S3, retrieves
# the account hash, and writes it to .env.
#
# Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 2.10

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${PROJECT_ROOT}/.env"

# --- Load .env ---
if [[ ! -f "${ENV_FILE}" ]]; then
    echo "ERROR: .env file not found at ${ENV_FILE}" >&2
    echo "Please create a .env file with SCHWAB_API_KEY, SCHWAB_SECRET, SCHWAB_CALLBACK_URL, and SCHWAB_TOKEN_PATH." >&2
    exit 1
fi

# Source the .env file
set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

# --- Validate required variables ---
MISSING_VARS=()

if [[ -z "${SCHWAB_API_KEY:-}" ]]; then
    MISSING_VARS+=("SCHWAB_API_KEY")
fi

if [[ -z "${SCHWAB_SECRET:-}" ]]; then
    MISSING_VARS+=("SCHWAB_SECRET")
fi

if [[ -z "${SCHWAB_CALLBACK_URL:-}" ]]; then
    MISSING_VARS+=("SCHWAB_CALLBACK_URL")
fi

if [[ -z "${SCHWAB_TOKEN_PATH:-}" ]]; then
    MISSING_VARS+=("SCHWAB_TOKEN_PATH")
fi

if [[ ${#MISSING_VARS[@]} -gt 0 ]]; then
    echo "ERROR: The following required variables are missing or empty in .env:" >&2
    for var in "${MISSING_VARS[@]}"; do
        echo "  - ${var}" >&2
    done
    exit 1
fi

# --- Build OAuth authorization URL ---
AUTH_URL="https://api.schwabapi.com/v1/oauth/authorize?client_id=${SCHWAB_API_KEY}&redirect_uri=${SCHWAB_CALLBACK_URL}"

echo "=== Schwab OAuth Token Generation ==="
echo ""
echo "Opening Firefox with Schwab authorization URL..."
echo "URL: ${AUTH_URL}"
echo ""

# Launch Firefox (background, suppress output)
firefox "${AUTH_URL}" 2>/dev/null &

echo "After logging in and authorizing the application, you will be redirected."
echo "Copy the FULL redirect URL from your browser's address bar and paste it below."
echo ""
read -rp "Paste the redirect URL here: " REDIRECT_URL

if [[ -z "${REDIRECT_URL}" ]]; then
    echo "ERROR: No redirect URL provided." >&2
    exit 1
fi

# --- Exchange redirect URL for token via schwab-py ---
echo ""
echo "Exchanging authorization code for token..."

# Use Python with schwab-py to perform the token exchange
PYTHON_SCRIPT=$(cat <<'PYTHON_EOF'
import sys
import json
import os

try:
    import schwab.auth
    import schwab.client
    import boto3
except ImportError as e:
    print(f"ERROR: Required package not installed: {e}", file=sys.stderr)
    print("Please install schwab-py and boto3: pip install schwab-py boto3", file=sys.stderr)
    sys.exit(1)

api_key = os.environ["SCHWAB_API_KEY"]
secret = os.environ["SCHWAB_SECRET"]
callback_url = os.environ["SCHWAB_CALLBACK_URL"]
token_path = os.environ["SCHWAB_TOKEN_PATH"]
redirect_url = os.environ["REDIRECT_URL"]
env_file = os.environ["ENV_FILE"]

# Parse S3 bucket and key from token path (format: bucket/key)
parts = token_path.split("/", 1)
if len(parts) != 2 or not parts[0] or not parts[1]:
    print(f"ERROR: SCHWAB_TOKEN_PATH must be in format 'bucket/key', got: {token_path}", file=sys.stderr)
    sys.exit(1)

s3_bucket = parts[0]
s3_key = parts[1]

# Local temp path for token file
import tempfile
local_token_path = os.path.join(tempfile.gettempdir(), "schwab_token.json")

# Exchange the redirect URL for a token
try:
    client = schwab.auth.client_from_received_url(
        api_key,
        secret,
        callback_url,
        redirect_url,
        token_path=local_token_path
    )
except Exception as e:
    print(f"ERROR: Token exchange failed: {e}", file=sys.stderr)
    sys.exit(1)

print("Token exchange successful.")

# Upload token to S3
try:
    s3 = boto3.client("s3")
    s3.upload_file(local_token_path, s3_bucket, s3_key)
    print(f"Token uploaded to s3://{s3_bucket}/{s3_key}")
except Exception as e:
    print(f"ERROR: S3 upload failed: {e}", file=sys.stderr)
    sys.exit(1)

# Retrieve account hash
try:
    response = client.get_account_numbers()
    if response.status_code != 200:
        print(f"ERROR: Failed to retrieve account numbers. Status: {response.status_code}", file=sys.stderr)
        sys.exit(1)

    accounts = response.json()
    if not accounts:
        print("ERROR: No accounts found.", file=sys.stderr)
        sys.exit(1)

    account_hash = accounts[0].get("hashValue", "")
    if not account_hash:
        print("ERROR: Account hash not found in response.", file=sys.stderr)
        sys.exit(1)

    print(f"Account hash retrieved: {account_hash}")
except Exception as e:
    print(f"ERROR: Account hash retrieval failed: {e}", file=sys.stderr)
    sys.exit(1)

# Write account hash to .env file
try:
    with open(env_file, "r") as f:
        env_content = f.read()

    # Replace placeholder or existing value
    if "SCHWAB_ACCOUNT_HASH=" in env_content:
        import re
        env_content = re.sub(
            r"SCHWAB_ACCOUNT_HASH=.*",
            f"SCHWAB_ACCOUNT_HASH={account_hash}",
            env_content
        )
    else:
        env_content += f"\nSCHWAB_ACCOUNT_HASH={account_hash}\n"

    with open(env_file, "w") as f:
        f.write(env_content)

    print(f"Account hash written to .env file.")
except Exception as e:
    print(f"ERROR: Failed to write account hash to .env: {e}", file=sys.stderr)
    sys.exit(1)

# Print success summary
print("")
print("=" * 50)
print("SUCCESS: Schwab OAuth token generation complete!")
print("=" * 50)
print(f"  Token S3 URI: s3://{s3_bucket}/{s3_key}")
print(f"  Account Hash: {account_hash}")
print(f"  .env updated: {env_file}")
print("")
print("You can now proceed with deploying the trading system.")
PYTHON_EOF
)

export REDIRECT_URL
export ENV_FILE

python3 -c "${PYTHON_SCRIPT}"
