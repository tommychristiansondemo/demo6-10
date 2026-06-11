"""Unit tests for the MCP server token manager module."""

import json
import os
import tempfile
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from mcp_server.token_manager import (
    download_token,
    upload_token,
    parse_token_path,
    start_token_sync,
)


class TestDownloadToken:
    """Tests for download_token function."""

    @patch("mcp_server.token_manager._get_s3_client")
    def test_successful_download(self, mock_get_client):
        """Token downloads successfully from S3."""
        mock_s3 = MagicMock()
        mock_get_client.return_value = mock_s3

        result = download_token("my-bucket", "tokens/token.json")

        mock_s3.download_file.assert_called_once_with(
            "my-bucket", "tokens/token.json", result
        )
        assert result.endswith("schwab_token.json")

    @patch("mcp_server.token_manager._get_s3_client")
    def test_token_not_found_raises_system_exit(self, mock_get_client):
        """Missing token in S3 raises SystemExit with proper log."""
        mock_s3 = MagicMock()
        mock_get_client.return_value = mock_s3
        mock_s3.download_file.side_effect = ClientError(
            {"Error": {"Code": "404", "Message": "Not Found"}},
            "GetObject",
        )

        with pytest.raises(SystemExit) as exc_info:
            download_token("my-bucket", "tokens/token.json")

        assert exc_info.value.code == 1

    @patch("mcp_server.token_manager._get_s3_client")
    def test_no_such_key_raises_system_exit(self, mock_get_client):
        """NoSuchKey error raises SystemExit."""
        mock_s3 = MagicMock()
        mock_get_client.return_value = mock_s3
        mock_s3.download_file.side_effect = ClientError(
            {"Error": {"Code": "NoSuchKey", "Message": "No such key"}},
            "GetObject",
        )

        with pytest.raises(SystemExit) as exc_info:
            download_token("my-bucket", "tokens/token.json")

        assert exc_info.value.code == 1

    @patch("mcp_server.token_manager._get_s3_client")
    def test_other_client_error_raises_system_exit(self, mock_get_client):
        """Other S3 errors also raise SystemExit."""
        mock_s3 = MagicMock()
        mock_get_client.return_value = mock_s3
        mock_s3.download_file.side_effect = ClientError(
            {"Error": {"Code": "403", "Message": "Forbidden"}},
            "GetObject",
        )

        with pytest.raises(SystemExit) as exc_info:
            download_token("my-bucket", "tokens/token.json")

        assert exc_info.value.code == 1


class TestUploadToken:
    """Tests for upload_token function."""

    @patch("mcp_server.token_manager._get_s3_client")
    def test_successful_upload(self, mock_get_client):
        """Token uploads successfully to S3."""
        mock_s3 = MagicMock()
        mock_get_client.return_value = mock_s3

        upload_token("/tmp/token.json", "my-bucket", "tokens/token.json")

        mock_s3.upload_file.assert_called_once_with(
            "/tmp/token.json", "my-bucket", "tokens/token.json"
        )

    @patch("mcp_server.token_manager._get_s3_client")
    def test_upload_failure_raises(self, mock_get_client):
        """Upload failures propagate ClientError to caller."""
        mock_s3 = MagicMock()
        mock_get_client.return_value = mock_s3
        mock_s3.upload_file.side_effect = ClientError(
            {"Error": {"Code": "500", "Message": "Internal Server Error"}},
            "PutObject",
        )

        with pytest.raises(ClientError):
            upload_token("/tmp/token.json", "my-bucket", "tokens/token.json")


class TestParseTokenPath:
    """Tests for parse_token_path function."""

    def test_valid_path(self):
        """Parses bucket/key format correctly."""
        bucket, key = parse_token_path("my-bucket/tokens/token.json")
        assert bucket == "my-bucket"
        assert key == "tokens/token.json"

    def test_single_level_key(self):
        """Parses bucket/file.json format."""
        bucket, key = parse_token_path("bucket/token.json")
        assert bucket == "bucket"
        assert key == "token.json"

    def test_missing_key_raises(self):
        """Raises ValueError when no key is present."""
        with pytest.raises(ValueError):
            parse_token_path("just-a-bucket")

    def test_empty_bucket_raises(self):
        """Raises ValueError when bucket is empty."""
        with pytest.raises(ValueError):
            parse_token_path("/some/key")

    def test_empty_key_raises(self):
        """Raises ValueError when key is empty."""
        with pytest.raises(ValueError):
            parse_token_path("bucket/")


class TestStartTokenSync:
    """Tests for start_token_sync background task."""

    @pytest.mark.asyncio
    @patch("mcp_server.token_manager.upload_token")
    async def test_sync_calls_upload_periodically(self, mock_upload):
        """Token sync uploads on interval."""
        import asyncio

        task = asyncio.create_task(
            start_token_sync("/tmp/token.json", "bucket", "key", interval=0.1)
        )
        await asyncio.sleep(0.35)
        task.cancel()

        try:
            await task
        except asyncio.CancelledError:
            pass

        # Should have been called at least 2 times in 0.35s with 0.1s interval
        assert mock_upload.call_count >= 2

    @pytest.mark.asyncio
    @patch("mcp_server.token_manager.upload_token")
    async def test_sync_continues_on_upload_failure(self, mock_upload):
        """Token sync continues running after upload failure."""
        import asyncio

        mock_upload.side_effect = ClientError(
            {"Error": {"Code": "500", "Message": "Error"}},
            "PutObject",
        )

        task = asyncio.create_task(
            start_token_sync("/tmp/token.json", "bucket", "key", interval=0.1)
        )
        await asyncio.sleep(0.35)
        task.cancel()

        try:
            await task
        except asyncio.CancelledError:
            pass

        # Should have retried despite failures
        assert mock_upload.call_count >= 2
