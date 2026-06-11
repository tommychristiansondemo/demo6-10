"""Unit tests for mcp_server/watchlist.py."""

import json
from datetime import date
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from mcp_server.watchlist import (
    check_etag,
    get_monthly_expiration,
    load_symbols,
    select_itm_options,
    resolve_option_chains,
)


class TestGetMonthlyExpiration:
    """Tests for get_monthly_expiration."""

    def test_before_third_friday_returns_current_month(self):
        # January 2024: third Friday is Jan 19
        assert get_monthly_expiration(date(2024, 1, 1)) == date(2024, 1, 19)

    def test_on_third_friday_returns_current_month(self):
        # January 2024: third Friday is Jan 19
        assert get_monthly_expiration(date(2024, 1, 19)) == date(2024, 1, 19)

    def test_after_third_friday_returns_next_month(self):
        # January 2024: third Friday is Jan 19; next month's is Feb 16
        assert get_monthly_expiration(date(2024, 1, 20)) == date(2024, 2, 16)

    def test_december_wraps_to_january(self):
        # December 2024: third Friday is Dec 20; after that -> Jan 2025 third Friday is Jan 17
        assert get_monthly_expiration(date(2024, 12, 21)) == date(2025, 1, 17)

    def test_month_starting_on_friday(self):
        # March 2024 starts on Friday; first Friday is Mar 1, third Friday is Mar 15
        assert get_monthly_expiration(date(2024, 3, 1)) == date(2024, 3, 15)

    def test_month_starting_on_saturday(self):
        # June 2024 starts on Saturday; first Friday is Jun 7, third Friday is Jun 21
        assert get_monthly_expiration(date(2024, 6, 1)) == date(2024, 6, 21)


class TestSelectItmOptions:
    """Tests for select_itm_options."""

    def test_basic_itm_selection(self):
        chain = {
            "callExpDateMap": {
                "2024-01-19:5": {
                    "140.0": [{"symbol": "AAPL_011924C140"}],
                    "145.0": [{"symbol": "AAPL_011924C145"}],
                    "150.0": [{"symbol": "AAPL_011924C150"}],
                    "155.0": [{"symbol": "AAPL_011924C155"}],
                    "160.0": [{"symbol": "AAPL_011924C160"}],
                }
            },
            "putExpDateMap": {
                "2024-01-19:5": {
                    "155.0": [{"symbol": "AAPL_011924P155"}],
                    "160.0": [{"symbol": "AAPL_011924P160"}],
                    "165.0": [{"symbol": "AAPL_011924P165"}],
                    "170.0": [{"symbol": "AAPL_011924P170"}],
                    "175.0": [{"symbol": "AAPL_011924P175"}],
                }
            },
        }
        current_price = 152.0

        calls, puts = select_itm_options(chain, current_price)

        # ITM calls: strikes < 152 -> 150, 145, 140; ordered by decreasing strike
        assert calls == ["AAPL_011924C150", "AAPL_011924C145", "AAPL_011924C140"]
        # ITM puts: strikes > 152 -> 155, 160, 165; ordered by increasing strike
        assert puts == ["AAPL_011924P155", "AAPL_011924P160", "AAPL_011924P165"]

    def test_fewer_than_3_itm_calls(self):
        chain = {
            "callExpDateMap": {
                "2024-01-19:5": {
                    "148.0": [{"symbol": "AAPL_C148"}],
                    "155.0": [{"symbol": "AAPL_C155"}],
                }
            },
            "putExpDateMap": {},
        }
        current_price = 150.0

        calls, puts = select_itm_options(chain, current_price)

        # Only one ITM call (strike 148 < 150)
        assert calls == ["AAPL_C148"]
        assert puts == []

    def test_zero_itm_contracts(self):
        chain = {
            "callExpDateMap": {
                "2024-01-19:5": {
                    "155.0": [{"symbol": "AAPL_C155"}],
                    "160.0": [{"symbol": "AAPL_C160"}],
                }
            },
            "putExpDateMap": {
                "2024-01-19:5": {
                    "140.0": [{"symbol": "AAPL_P140"}],
                    "145.0": [{"symbol": "AAPL_P145"}],
                }
            },
        }
        current_price = 150.0

        calls, puts = select_itm_options(chain, current_price)

        # No ITM calls (all strikes >= 150)
        # Actually 155 and 160 are NOT < 150, so no ITM calls
        assert calls == []
        # No ITM puts (all strikes <= 150, need > 150)
        assert puts == []

    def test_empty_chain(self):
        chain = {"callExpDateMap": {}, "putExpDateMap": {}}
        calls, puts = select_itm_options(chain, 150.0)
        assert calls == []
        assert puts == []

    def test_missing_chain_keys(self):
        chain = {}
        calls, puts = select_itm_options(chain, 150.0)
        assert calls == []
        assert puts == []

    def test_max_3_calls_and_puts(self):
        chain = {
            "callExpDateMap": {
                "2024-01-19:5": {
                    "140.0": [{"symbol": "C140"}],
                    "141.0": [{"symbol": "C141"}],
                    "142.0": [{"symbol": "C142"}],
                    "143.0": [{"symbol": "C143"}],
                    "144.0": [{"symbol": "C144"}],
                }
            },
            "putExpDateMap": {
                "2024-01-19:5": {
                    "151.0": [{"symbol": "P151"}],
                    "152.0": [{"symbol": "P152"}],
                    "153.0": [{"symbol": "P153"}],
                    "154.0": [{"symbol": "P154"}],
                    "155.0": [{"symbol": "P155"}],
                }
            },
        }
        current_price = 150.0

        calls, puts = select_itm_options(chain, current_price)

        # All 5 calls are ITM, take top 3 by decreasing strike
        assert len(calls) == 3
        assert calls == ["C144", "C143", "C142"]
        # All 5 puts are ITM, take top 3 by increasing strike
        assert len(puts) == 3
        assert puts == ["P151", "P152", "P153"]

    def test_call_at_exact_price_is_not_itm(self):
        chain = {
            "callExpDateMap": {
                "2024-01-19:5": {
                    "150.0": [{"symbol": "C150"}],
                    "149.0": [{"symbol": "C149"}],
                }
            },
            "putExpDateMap": {
                "2024-01-19:5": {
                    "150.0": [{"symbol": "P150"}],
                    "151.0": [{"symbol": "P151"}],
                }
            },
        }
        current_price = 150.0

        calls, puts = select_itm_options(chain, current_price)

        # Call at strike 150 is NOT ITM (need strike < price)
        assert calls == ["C149"]
        # Put at strike 150 is NOT ITM (need strike > price)
        assert puts == ["P151"]


class TestLoadSymbols:
    """Tests for load_symbols."""

    @patch("mcp_server.watchlist.boto3.client")
    def test_valid_symbols(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.get_object.return_value = {
            "ETag": '"abc123"',
            "Body": MagicMock(read=MagicMock(return_value=json.dumps(["AAPL", "MSFT", "GOOGL"]).encode())),
        }

        symbols, etag = load_symbols("my-bucket", "config/symbols.json")

        assert symbols == ["AAPL", "MSFT", "GOOGL"]
        assert etag == '"abc123"'

    @patch("mcp_server.watchlist.boto3.client")
    def test_empty_array(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.get_object.return_value = {
            "ETag": '"abc123"',
            "Body": MagicMock(read=MagicMock(return_value=b"[]")),
        }

        symbols, etag = load_symbols("my-bucket", "config/symbols.json")

        assert symbols == []
        assert etag == '"abc123"'

    @patch("mcp_server.watchlist.boto3.client")
    def test_invalid_json(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.get_object.return_value = {
            "ETag": '"abc123"',
            "Body": MagicMock(read=MagicMock(return_value=b"not json")),
        }

        symbols, etag = load_symbols("my-bucket", "config/symbols.json")

        assert symbols == []
        assert etag == ""

    @patch("mcp_server.watchlist.boto3.client")
    def test_filters_invalid_tickers(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        data = json.dumps(["AAPL", "lowercase", "TOOLONGTICKERX", "", "MSFT", "123"]).encode()
        mock_s3.get_object.return_value = {
            "ETag": '"abc123"',
            "Body": MagicMock(read=MagicMock(return_value=data)),
        }

        symbols, etag = load_symbols("my-bucket", "config/symbols.json")

        assert symbols == ["AAPL", "MSFT"]
        assert etag == '"abc123"'

    @patch("mcp_server.watchlist.boto3.client")
    def test_s3_error(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.get_object.side_effect = ClientError(
            {"Error": {"Code": "NoSuchKey", "Message": "Not found"}}, "GetObject"
        )

        symbols, etag = load_symbols("my-bucket", "config/symbols.json")

        assert symbols == []
        assert etag == ""

    @patch("mcp_server.watchlist.boto3.client")
    def test_limits_to_50_symbols(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        data = json.dumps([f"SYM{i:02d}" for i in range(60)]).encode()
        mock_s3.get_object.return_value = {
            "ETag": '"abc123"',
            "Body": MagicMock(read=MagicMock(return_value=data)),
        }

        symbols, etag = load_symbols("my-bucket", "config/symbols.json")

        # The tickers contain digits so they won't pass isalpha() check
        # Let's use valid alphabetic tickers instead
        assert len(symbols) <= 50

    @patch("mcp_server.watchlist.boto3.client")
    def test_limits_to_50_valid_symbols(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        # Generate 60 valid uppercase alpha tickers
        import string
        tickers = [f"T{chr(65 + (i // 26))}{chr(65 + (i % 26))}" for i in range(60)]
        data = json.dumps(tickers).encode()
        mock_s3.get_object.return_value = {
            "ETag": '"abc123"',
            "Body": MagicMock(read=MagicMock(return_value=data)),
        }

        symbols, etag = load_symbols("my-bucket", "config/symbols.json")

        assert len(symbols) == 50


class TestCheckEtag:
    """Tests for check_etag."""

    @patch("mcp_server.watchlist.boto3.client")
    def test_etag_unchanged(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.head_object.return_value = {"ETag": '"abc123"'}

        result = check_etag("my-bucket", "config/symbols.json", '"abc123"')

        assert result is False

    @patch("mcp_server.watchlist.boto3.client")
    def test_etag_changed(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.head_object.return_value = {"ETag": '"def456"'}

        result = check_etag("my-bucket", "config/symbols.json", '"abc123"')

        assert result is True

    @patch("mcp_server.watchlist.boto3.client")
    def test_etag_check_error(self, mock_boto3_client):
        mock_s3 = MagicMock()
        mock_boto3_client.return_value = mock_s3
        mock_s3.head_object.side_effect = ClientError(
            {"Error": {"Code": "NoSuchKey", "Message": "Not found"}}, "HeadObject"
        )

        result = check_etag("my-bucket", "config/symbols.json", '"abc123"')

        assert result is False


class TestResolveOptionChains:
    """Tests for resolve_option_chains."""

    def test_successful_resolution(self):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "underlyingPrice": 150.0,
            "callExpDateMap": {
                "2024-01-19:5": {
                    "145.0": [{"symbol": "AAPL_C145"}],
                    "148.0": [{"symbol": "AAPL_C148"}],
                }
            },
            "putExpDateMap": {
                "2024-01-19:5": {
                    "152.0": [{"symbol": "AAPL_P152"}],
                    "155.0": [{"symbol": "AAPL_P155"}],
                }
            },
        }
        mock_client.get_option_chain.return_value = mock_response

        results = resolve_option_chains(
            mock_client, ["AAPL"], expiration_date=date(2024, 1, 19)
        )

        assert "AAPL" in results
        calls, puts = results["AAPL"]
        # ITM calls: 148, 145 (both < 150), ordered by decreasing strike
        assert calls == ["AAPL_C148", "AAPL_C145"]
        # ITM puts: 152, 155 (both > 150), ordered by increasing strike
        assert puts == ["AAPL_P152", "AAPL_P155"]

    def test_api_error_returns_empty(self):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_client.get_option_chain.return_value = mock_response

        results = resolve_option_chains(
            mock_client, ["AAPL"], expiration_date=date(2024, 1, 19)
        )

        assert results["AAPL"] == ([], [])

    def test_exception_returns_empty(self):
        mock_client = MagicMock()
        mock_client.get_option_chain.side_effect = Exception("Network error")

        results = resolve_option_chains(
            mock_client, ["AAPL"], expiration_date=date(2024, 1, 19)
        )

        assert results["AAPL"] == ([], [])

    def test_zero_underlying_price(self):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "underlyingPrice": 0.0,
            "callExpDateMap": {},
            "putExpDateMap": {},
        }
        mock_client.get_option_chain.return_value = mock_response

        results = resolve_option_chains(
            mock_client, ["AAPL"], expiration_date=date(2024, 1, 19)
        )

        assert results["AAPL"] == ([], [])

    def test_multiple_symbols(self):
        mock_client = MagicMock()

        def make_response(symbol):
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {
                "underlyingPrice": 100.0,
                "callExpDateMap": {
                    "2024-01-19:5": {
                        "95.0": [{"symbol": f"{symbol}_C95"}],
                    }
                },
                "putExpDateMap": {
                    "2024-01-19:5": {
                        "105.0": [{"symbol": f"{symbol}_P105"}],
                    }
                },
            }
            return resp

        mock_client.get_option_chain.side_effect = [
            make_response("AAPL"),
            make_response("MSFT"),
        ]

        results = resolve_option_chains(
            mock_client, ["AAPL", "MSFT"], expiration_date=date(2024, 1, 19)
        )

        assert len(results) == 2
        assert results["AAPL"] == (["AAPL_C95"], ["AAPL_P105"])
        assert results["MSFT"] == (["MSFT_C95"], ["MSFT_P105"])

    def test_empty_symbols_list(self):
        mock_client = MagicMock()

        results = resolve_option_chains(
            mock_client, [], expiration_date=date(2024, 1, 19)
        )

        assert results == {}
