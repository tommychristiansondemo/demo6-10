#!/usr/bin/env python3
"""
refresh_token.py - OAuth token management for the Schwab API.

Handles:
- OAuth2 authorization code flow for initial token acquisition
- Token refresh using the refresh_token grant type
- Stores tokens in AWS SSM Parameter Store (SecureString)
- Reads SCHWAB_CLIENT_ID, SCHWAB_CLIENT_SECRET from environment or SSM
- Supports both initial authorization and refresh-only modes

Token endpoint: https://api.schwabapi.com/v1/oauth/token
Stores access_token and refresh_token as separate SSM parameters.
Includes expiration tracking.

Can be run as a standalone script or imported as a module.

Requirements: 2.1-2.10
"""

import argparse
import base64
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlencode, urlparse, parse_qs

import boto3
import requests
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

# --- Constants ---
TOKEN_ENDPOINT = "https://api.schwabapi.com/v1/oauth/token"
AUTH_ENDPOINT = "https://api.schwabapi.com/v1/oauth/authorize"
SSM_PREFIX = "/trading-demo/schwab"
SSM_ACCESS_TOKEN_PARAM = f"{SSM_PREFIX}/access-token"
SSM_REFRESH_TOKEN_PARAM = f"{SSM_PREFIX}/refresh-token"
SSM_TOKEN_EXPIRY_PARAM = f"{SSM_PREFIX}/token-expiry"
SSM_CLIENT_ID_PARAM = f"{SSM_PREFIX}/client-id"
SSM_CLIENT_SECRET_PARAM = f"{SSM_PREFIX}/client-secret"


def get_ssm_client(region: str = "us-east-1"):
    """Create an SSM client."""
    return boto3.client("ssm", region_name=region)


def get_credentials(region: str = "us-east-1") -> tuple[str, str, str]:
    """Read SCHWAB_CLIENT_ID, SCHWAB_CLIENT_SECRET, and callback URL from environment or SSM.

    Checks environment variables first, falls back to SSM Parameter Store.

    Args:
        region: AWS region for SSM client.

    Returns:
        Tuple of (client_id, client_secret, callback_url).

    Raises:
        SystemExit: If credentials cannot be found.
    """
    client_id = os.environ.get("SCHWAB_CLIENT_ID") or os.environ.get("SCHWAB_API_KEY")
    client_secret = os.environ.get("SCHWAB_CLIENT_SECRET") or os.environ.get("SCHWAB_SECRET")
    callback_url = os.environ.get("SCHWAB_CALLBACK_URL", "https://127.0.0.1")

    if client_id and client_secret:
        logger.info("Loaded credentials from environment variables.")
        return client_id, client_secret, callback_url

    # Fall back to SSM
    logger.info("Credentials not in environment, checking SSM Parameter Store...")
    ssm = get_ssm_client(region)
    try:
        if not client_id:
            resp = ssm.get_parameter(Name=SSM_CLIENT_ID_PARAM, WithDecryption=True)
            client_id = resp["Parameter"]["Value"]
        if not client_secret:
            resp = ssm.get_parameter(Name=SSM_CLIENT_SECRET_PARAM, WithDecryption=True)
            client_secret = resp["Parameter"]["Value"]
    except ClientError as e:
        logger.error(f"Failed to retrieve credentials from SSM: {e}")
        print(
            "ERROR: SCHWAB_CLIENT_ID and SCHWAB_CLIENT_SECRET must be set as environment "
            "variables or stored in SSM Parameter Store.",
            file=sys.stderr,
        )
        sys.exit(1)

    if not client_id or not client_secret:
        print(
            "ERROR: SCHWAB_CLIENT_ID and SCHWAB_CLIENT_SECRET are required.",
            file=sys.stderr,
        )
        sys.exit(1)

    return client_id, client_secret, callback_url


def store_token_in_ssm(
    access_token: str,
    refresh_token: str,
    expires_in: int,
    region: str = "us-east-1",
) -> None:
    """Store tokens in AWS SSM Parameter Store as SecureString parameters.

    Args:
        access_token: The OAuth access token.
        refresh_token: The OAuth refresh token.
        expires_in: Token lifetime in seconds.
        region: AWS region for SSM client.
    """
    ssm = get_ssm_client(region)
    expiry_time = datetime.now(timezone.utc).timestamp() + expires_in
    expiry_iso = datetime.fromtimestamp(expiry_time, tz=timezone.utc).isoformat()

    params = [
        (SSM_ACCESS_TOKEN_PARAM, access_token, "Access token for Schwab API"),
        (SSM_REFRESH_TOKEN_PARAM, refresh_token, "Refresh token for Schwab API"),
        (SSM_TOKEN_EXPIRY_PARAM, expiry_iso, "Token expiration timestamp (ISO 8601)"),
    ]

    for name, value, description in params:
        try:
            ssm.put_parameter(
                Name=name,
                Value=value,
                Type="SecureString",
                Description=description,
                Overwrite=True,
            )
            logger.info(f"Stored parameter: {name}")
        except ClientError as e:
            logger.error(f"Failed to store parameter {name}: {e}")
            raise

    print(f"Tokens stored in SSM Parameter Store under {SSM_PREFIX}/")
    print(f"  Access token expires: {expiry_iso}")


def get_stored_refresh_token(region: str = "us-east-1") -> str | None:
    """Retrieve the stored refresh token from SSM.

    Args:
        region: AWS region for SSM client.

    Returns:
        The refresh token string, or None if not found.
    """
    ssm = get_ssm_client(region)
    try:
        resp = ssm.get_parameter(Name=SSM_REFRESH_TOKEN_PARAM, WithDecryption=True)
        return resp["Parameter"]["Value"]
    except ClientError:
        return None


def get_token_expiry(region: str = "us-east-1") -> str | None:
    """Retrieve the token expiry timestamp from SSM.

    Args:
        region: AWS region for SSM client.

    Returns:
        The expiry ISO timestamp string, or None if not found.
    """
    ssm = get_ssm_client(region)
    try:
        resp = ssm.get_parameter(Name=SSM_TOKEN_EXPIRY_PARAM, WithDecryption=True)
        return resp["Parameter"]["Value"]
    except ClientError:
        return None


def build_auth_header(client_id: str, client_secret: str) -> str:
    """Build the Basic auth header for the token endpoint.

    Args:
        client_id: Schwab API client ID.
        client_secret: Schwab API client secret.

    Returns:
        Base64-encoded Authorization header value.
    """
    credentials = f"{client_id}:{client_secret}"
    encoded = base64.b64encode(credentials.encode()).decode()
    return f"Basic {encoded}"


def exchange_authorization_code(
    code: str,
    client_id: str,
    client_secret: str,
    callback_url: str,
) -> dict:
    """Exchange an authorization code for access and refresh tokens.

    Args:
        code: The authorization code from the OAuth redirect.
        client_id: Schwab API client ID.
        client_secret: Schwab API client secret.
        callback_url: The registered callback URL.

    Returns:
        Token response dictionary with access_token, refresh_token, expires_in.

    Raises:
        SystemExit: If the exchange fails.
    """
    headers = {
        "Authorization": build_auth_header(client_id, client_secret),
        "Content-Type": "application/x-www-form-urlencoded",
    }

    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": callback_url,
    }

    response = requests.post(TOKEN_ENDPOINT, headers=headers, data=data)

    if response.status_code != 200:
        logger.error(f"Token exchange failed: {response.status_code} - {response.text}")
        print(f"ERROR: Token exchange failed: {response.status_code}", file=sys.stderr)
        print(f"Response: {response.text}", file=sys.stderr)
        sys.exit(1)

    token_data = response.json()
    logger.info("Authorization code exchange successful.")
    return token_data


def refresh_access_token(
    refresh_token: str,
    client_id: str,
    client_secret: str,
) -> dict:
    """Refresh an access token using a refresh token.

    Args:
        refresh_token: The current refresh token.
        client_id: Schwab API client ID.
        client_secret: Schwab API client secret.

    Returns:
        Token response dictionary with new access_token, refresh_token, expires_in.

    Raises:
        SystemExit: If the refresh fails.
    """
    headers = {
        "Authorization": build_auth_header(client_id, client_secret),
        "Content-Type": "application/x-www-form-urlencoded",
    }

    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }

    response = requests.post(TOKEN_ENDPOINT, headers=headers, data=data)

    if response.status_code != 200:
        logger.error(f"Token refresh failed: {response.status_code} - {response.text}")
        print(f"ERROR: Token refresh failed: {response.status_code}", file=sys.stderr)
        print(f"Response: {response.text}", file=sys.stderr)
        sys.exit(1)

    token_data = response.json()
    logger.info("Token refresh successful.")
    return token_data


def do_initial_authorization(
    client_id: str,
    client_secret: str,
    callback_url: str,
    region: str = "us-east-1",
) -> None:
    """Perform the full OAuth2 authorization code flow.

    Builds the authorization URL, prompts the user to authorize in browser,
    accepts the redirect URL, extracts the code, exchanges it for tokens,
    and stores them in SSM.

    Args:
        client_id: Schwab API client ID.
        client_secret: Schwab API client secret.
        callback_url: The registered callback URL.
        region: AWS region for SSM storage.
    """
    # Build authorization URL
    params = {
        "client_id": client_id,
        "redirect_uri": callback_url,
    }
    auth_url = f"{AUTH_ENDPOINT}?{urlencode(params)}"

    print("\n=== Schwab OAuth2 Authorization ===\n")
    print("Open the following URL in your browser to authorize:")
    print(f"\n  {auth_url}\n")

    # Try to open browser
    try:
        import webbrowser
        webbrowser.open(auth_url)
        print("(Browser opened automatically)")
    except Exception:
        print("(Please open the URL manually)")

    print("\nAfter authorizing, you will be redirected to your callback URL.")
    print("Copy the FULL redirect URL from your browser and paste it below.\n")

    redirect_url = input("Paste redirect URL: ").strip()

    if not redirect_url:
        print("ERROR: No redirect URL provided.", file=sys.stderr)
        sys.exit(1)

    # Extract authorization code from redirect URL
    parsed = urlparse(redirect_url)
    query_params = parse_qs(parsed.query)

    code = query_params.get("code", [None])[0]
    if not code:
        print("ERROR: No authorization code found in the redirect URL.", file=sys.stderr)
        print(f"URL received: {redirect_url}", file=sys.stderr)
        sys.exit(1)

    print("\nExchanging authorization code for tokens...")

    # Exchange code for tokens
    token_data = exchange_authorization_code(code, client_id, client_secret, callback_url)

    access_token = token_data.get("access_token")
    refresh_token = token_data.get("refresh_token")
    expires_in = token_data.get("expires_in", 1800)

    if not access_token or not refresh_token:
        print("ERROR: Token response missing access_token or refresh_token.", file=sys.stderr)
        sys.exit(1)

    # Store tokens in SSM
    store_token_in_ssm(access_token, refresh_token, expires_in, region)

    print("\n=== Authorization Complete ===")
    print(f"  Access token stored at: {SSM_ACCESS_TOKEN_PARAM}")
    print(f"  Refresh token stored at: {SSM_REFRESH_TOKEN_PARAM}")
    print(f"  Expiry stored at: {SSM_TOKEN_EXPIRY_PARAM}")


def do_refresh(
    client_id: str,
    client_secret: str,
    region: str = "us-east-1",
) -> None:
    """Refresh tokens using the stored refresh token.

    Reads the current refresh token from SSM, exchanges it for new tokens,
    and stores the updated tokens in SSM.

    Args:
        client_id: Schwab API client ID.
        client_secret: Schwab API client secret.
        region: AWS region for SSM storage.
    """
    # Get stored refresh token
    current_refresh_token = get_stored_refresh_token(region)
    if not current_refresh_token:
        print(
            "ERROR: No refresh token found in SSM. "
            "Run with --authorize first to perform initial authorization.",
            file=sys.stderr,
        )
        sys.exit(1)

    print("Refreshing access token...")

    # Refresh the token
    token_data = refresh_access_token(current_refresh_token, client_id, client_secret)

    access_token = token_data.get("access_token")
    refresh_token = token_data.get("refresh_token", current_refresh_token)
    expires_in = token_data.get("expires_in", 1800)

    if not access_token:
        print("ERROR: Token refresh response missing access_token.", file=sys.stderr)
        sys.exit(1)

    # Store updated tokens in SSM
    store_token_in_ssm(access_token, refresh_token, expires_in, region)

    print("\n=== Token Refresh Complete ===")


def get_access_token(region: str = "us-east-1") -> str | None:
    """Retrieve the current access token from SSM.

    Convenience function for importing this module into other code.

    Args:
        region: AWS region for SSM client.

    Returns:
        The access token string, or None if not found.
    """
    ssm = get_ssm_client(region)
    try:
        resp = ssm.get_parameter(Name=SSM_ACCESS_TOKEN_PARAM, WithDecryption=True)
        return resp["Parameter"]["Value"]
    except ClientError:
        return None


def is_token_expired(region: str = "us-east-1") -> bool:
    """Check if the stored token has expired.

    Args:
        region: AWS region for SSM client.

    Returns:
        True if the token is expired or expiry is unknown, False otherwise.
    """
    expiry = get_token_expiry(region)
    if not expiry:
        return True

    try:
        expiry_dt = datetime.fromisoformat(expiry)
        return datetime.now(timezone.utc) >= expiry_dt
    except (ValueError, TypeError):
        return True


def main():
    """Main entry point for standalone script execution."""
    parser = argparse.ArgumentParser(
        description="Schwab OAuth token management for the trading demo.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  # Initial authorization (opens browser for OAuth flow)
  python scripts/refresh_token.py --authorize

  # Refresh existing token
  python scripts/refresh_token.py --refresh

  # Check token status
  python scripts/refresh_token.py --status

Environment variables:
  SCHWAB_CLIENT_ID       Schwab API client ID (or SCHWAB_API_KEY)
  SCHWAB_CLIENT_SECRET   Schwab API client secret (or SCHWAB_SECRET)
  SCHWAB_CALLBACK_URL    OAuth callback URL (default: https://127.0.0.1)
  AWS_DEFAULT_REGION     AWS region (default: us-east-1)
""",
    )

    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--authorize",
        action="store_true",
        help="Perform initial OAuth2 authorization code flow",
    )
    mode_group.add_argument(
        "--refresh",
        action="store_true",
        help="Refresh the access token using the stored refresh token",
    )
    mode_group.add_argument(
        "--status",
        action="store_true",
        help="Check the current token status",
    )

    parser.add_argument(
        "--region",
        default=os.environ.get("AWS_DEFAULT_REGION", "us-east-1"),
        help="AWS region (default: us-east-1)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose logging",
    )

    args = parser.parse_args()

    # Configure logging
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    if args.status:
        # Check and display token status
        expiry = get_token_expiry(args.region)
        has_access = get_access_token(args.region) is not None
        has_refresh = get_stored_refresh_token(args.region) is not None
        expired = is_token_expired(args.region)

        print("\n=== Token Status ===")
        print(f"  Access token present:  {'Yes' if has_access else 'No'}")
        print(f"  Refresh token present: {'Yes' if has_refresh else 'No'}")
        print(f"  Token expiry:          {expiry or 'Unknown'}")
        print(f"  Token expired:         {'Yes' if expired else 'No'}")
        return

    # Load credentials
    client_id, client_secret, callback_url = get_credentials(args.region)

    if args.authorize:
        do_initial_authorization(client_id, client_secret, callback_url, args.region)
    elif args.refresh:
        do_refresh(client_id, client_secret, args.region)


if __name__ == "__main__":
    main()
