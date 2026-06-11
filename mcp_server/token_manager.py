"""Schwab token lifecycle management: S3 download/upload and schwab-py client initialization."""

import asyncio
import json
import logging
import os
import tempfile

import boto3
from botocore.exceptions import ClientError
import schwab
import schwab.auth
import schwab.client

logger = logging.getLogger(__name__)


def _get_s3_client():
    """Create an S3 client."""
    return boto3.client("s3")


def download_token(bucket: str, key: str) -> str:
    """Download token.json from S3 to a local temp path.

    Args:
        bucket: S3 bucket name containing the token file.
        key: S3 object key for the token file.

    Returns:
        Local file path where the token was downloaded.

    Raises:
        SystemExit: If the token file does not exist in S3.
    """
    s3 = _get_s3_client()
    local_path = os.path.join(tempfile.gettempdir(), "schwab_token.json")

    try:
        s3.download_file(bucket, key, local_path)
        logger.info(
            json.dumps({
                "event": "token_download_success",
                "bucket": bucket,
                "key": key,
                "local_path": local_path,
            })
        )
        return local_path
    except ClientError as e:
        error_code = e.response["Error"]["Code"]
        if error_code in ("404", "NoSuchKey"):
            logger.error(
                json.dumps({
                    "event": "token_not_found",
                    "bucket": bucket,
                    "key": key,
                    "message": (
                        "Token file not found in S3. "
                        "Please run scripts/get_schwab_token.sh to generate and upload the token."
                    ),
                })
            )
            raise SystemExit(1)
        else:
            logger.error(
                json.dumps({
                    "event": "token_download_error",
                    "bucket": bucket,
                    "key": key,
                    "error": str(e),
                })
            )
            raise SystemExit(1)


def upload_token(local_path: str, bucket: str, key: str) -> None:
    """Upload the local token file to S3 to persist token refreshes.

    Args:
        local_path: Local file path of the token file.
        bucket: S3 bucket name for the token file.
        key: S3 object key for the token file.

    Raises:
        ClientError: If the upload fails (caller handles retry logic).
    """
    s3 = _get_s3_client()
    s3.upload_file(local_path, bucket, key)
    logger.info(
        json.dumps({
            "event": "token_upload_success",
            "bucket": bucket,
            "key": key,
        })
    )


async def start_token_sync(local_path: str, bucket: str, key: str, interval: int = 60) -> None:
    """Background asyncio task that periodically uploads the local token file to S3.

    Runs indefinitely, uploading every `interval` seconds. On upload failure,
    logs the error and retries on the next interval without terminating.

    Args:
        local_path: Local file path of the token file.
        bucket: S3 bucket name for the token file.
        key: S3 object key for the token file.
        interval: Seconds between upload attempts (default 60).
    """
    while True:
        await asyncio.sleep(interval)
        try:
            upload_token(local_path, bucket, key)
        except ClientError as e:
            logger.error(
                json.dumps({
                    "event": "token_sync_upload_failed",
                    "bucket": bucket,
                    "key": key,
                    "error": str(e),
                    "message": "Will retry on next interval.",
                })
            )
        except Exception as e:
            logger.error(
                json.dumps({
                    "event": "token_sync_unexpected_error",
                    "bucket": bucket,
                    "key": key,
                    "error": str(e),
                    "message": "Will retry on next interval.",
                })
            )


def init_schwab_client(token_path: str, api_key: str, secret: str, callback_url: str) -> schwab.client.Client:
    """Initialize the schwab-py client with a local token file.

    schwab-py handles OAuth token refreshes internally using the token file.

    Args:
        token_path: Local path to the token.json file.
        api_key: Schwab API key.
        secret: Schwab API secret.
        callback_url: Schwab OAuth callback URL.

    Returns:
        An authenticated schwab.Client instance.
    """
    client = schwab.auth.client_from_token_file(token_path, api_key, secret)
    logger.info(
        json.dumps({
            "event": "schwab_client_initialized",
            "token_path": token_path,
        })
    )
    return client


def parse_token_path(token_path_env: str) -> tuple[str, str]:
    """Parse the SCHWAB_TOKEN_PATH env var into bucket and key.

    Expected format: "bucket-name/path/to/token.json"

    Args:
        token_path_env: The SCHWAB_TOKEN_PATH environment variable value.

    Returns:
        Tuple of (bucket, key).
    """
    parts = token_path_env.split("/", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(
            f"SCHWAB_TOKEN_PATH must be in format 'bucket/key', got: {token_path_env}"
        )
    return parts[0], parts[1]
