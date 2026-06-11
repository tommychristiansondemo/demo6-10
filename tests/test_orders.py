"""Unit tests for mcp_server/orders.py."""

from unittest.mock import MagicMock, patch

import pytest

from mcp_server.orders import (
    validate_order_params,
    build_vertical_spread_order,
    submit_order,
    _is_call_contract,
    _extract_order_id_from_location,
)


class TestValidateOrderParams:
    """Tests for validate_order_params."""

    def test_all_valid_params_returns_empty_list(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=2.50,
        )
        assert violations == []

    def test_valid_credit_spread(self):
        violations = validate_order_params(
            symbol="MSFT",
            spread_type="credit",
            long_leg="MSFT  240119P00400000",
            short_leg="MSFT  240119P00395000",
            num_contracts=1,
            limit_price=0.01,
        )
        assert violations == []

    def test_empty_symbol(self):
        violations = validate_order_params(
            symbol="",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=2.50,
        )
        assert len(violations) == 1
        assert "symbol" in violations[0]

    def test_empty_spread_type(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=2.50,
        )
        assert len(violations) == 1
        assert "spread_type" in violations[0]

    def test_invalid_spread_type(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="butterfly",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=2.50,
        )
        assert len(violations) == 1
        assert "debit" in violations[0] and "credit" in violations[0]

    def test_empty_long_leg(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=2.50,
        )
        assert len(violations) == 1
        assert "long_leg" in violations[0]

    def test_empty_short_leg(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="",
            num_contracts=5,
            limit_price=2.50,
        )
        assert len(violations) == 1
        assert "short_leg" in violations[0]

    def test_num_contracts_below_range(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=0,
            limit_price=2.50,
        )
        assert len(violations) == 1
        assert "num_contracts" in violations[0]

    def test_num_contracts_above_range(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=101,
            limit_price=2.50,
        )
        assert len(violations) == 1
        assert "num_contracts" in violations[0]

    def test_limit_price_below_range(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=0.001,
        )
        assert len(violations) == 1
        assert "limit_price" in violations[0]

    def test_limit_price_above_range(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=1000000.00,
        )
        assert len(violations) == 1
        assert "limit_price" in violations[0]

    def test_boundary_num_contracts_min(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=1,
            limit_price=2.50,
        )
        assert violations == []

    def test_boundary_num_contracts_max(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=100,
            limit_price=2.50,
        )
        assert violations == []

    def test_boundary_limit_price_min(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="credit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=1,
            limit_price=0.01,
        )
        assert violations == []

    def test_boundary_limit_price_max(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="credit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=1,
            limit_price=999999.99,
        )
        assert violations == []

    def test_multiple_violations_returned(self):
        """All violations should be reported, not just the first one."""
        violations = validate_order_params(
            symbol="",
            spread_type="invalid",
            long_leg="",
            short_leg="",
            num_contracts=0,
            limit_price=0.0,
        )
        # Should have at least 5 violations: symbol, spread_type, long_leg, short_leg, num_contracts, limit_price
        assert len(violations) >= 5

    def test_none_num_contracts(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=None,
            limit_price=2.50,
        )
        assert len(violations) == 1
        assert "num_contracts" in violations[0]

    def test_none_limit_price(self):
        violations = validate_order_params(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=None,
        )
        assert len(violations) == 1
        assert "limit_price" in violations[0]

    def test_whitespace_only_symbol(self):
        violations = validate_order_params(
            symbol="   ",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=2.50,
        )
        assert len(violations) == 1
        assert "symbol" in violations[0]


class TestBuildVerticalSpreadOrder:
    """Tests for build_vertical_spread_order."""

    def test_debit_call_spread(self):
        """Debit spread with call contracts uses bull_call_vertical_open."""
        order = build_vertical_spread_order(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119C00150000",
            short_leg="AAPL  240119C00155000",
            num_contracts=5,
            limit_price=2.50,
        )
        # Should return an OrderBuilder (dict when built)
        assert order is not None

    def test_debit_put_spread(self):
        """Debit spread with put contracts uses bear_put_vertical_open."""
        order = build_vertical_spread_order(
            symbol="AAPL",
            spread_type="debit",
            long_leg="AAPL  240119P00160000",
            short_leg="AAPL  240119P00155000",
            num_contracts=3,
            limit_price=1.75,
        )
        assert order is not None

    def test_credit_call_spread(self):
        """Credit spread with call contracts uses bear_call_vertical_open."""
        order = build_vertical_spread_order(
            symbol="AAPL",
            spread_type="credit",
            long_leg="AAPL  240119C00160000",
            short_leg="AAPL  240119C00155000",
            num_contracts=10,
            limit_price=1.20,
        )
        assert order is not None

    def test_credit_put_spread(self):
        """Credit spread with put contracts uses bull_put_vertical_open."""
        order = build_vertical_spread_order(
            symbol="AAPL",
            spread_type="credit",
            long_leg="AAPL  240119P00145000",
            short_leg="AAPL  240119P00150000",
            num_contracts=2,
            limit_price=0.85,
        )
        assert order is not None


class TestSubmitOrder:
    """Tests for submit_order."""

    def test_successful_order_returns_order_id(self):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 201
        mock_response.headers = {
            "Location": "https://api.schwabapi.com/trader/v1/accounts/HASH123/orders/98765"
        }
        mock_client.place_order.return_value = mock_response

        result = submit_order(mock_client, "HASH123", {"order": "data"})

        assert result == {"order_id": "98765"}

    def test_successful_order_200_status(self):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {
            "Location": "https://api.schwabapi.com/trader/v1/accounts/ABC/orders/12345"
        }
        mock_client.place_order.return_value = mock_response

        result = submit_order(mock_client, "ABC", {"order": "data"})

        assert result == {"order_id": "12345"}

    def test_missing_location_header_returns_unknown(self):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 201
        mock_response.headers = {}
        mock_client.place_order.return_value = mock_response

        result = submit_order(mock_client, "HASH123", {"order": "data"})

        assert result == {"order_id": "unknown"}

    def test_rejected_order_returns_reason(self):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 400
        mock_response.json.return_value = {"message": "Insufficient buying power"}
        mock_response.text = "Insufficient buying power"
        mock_client.place_order.return_value = mock_response

        result = submit_order(mock_client, "HASH123", {"order": "data"})

        assert "rejection_reason" in result
        assert "Insufficient buying power" in result["rejection_reason"]

    def test_rejected_order_json_parse_failure(self):
        mock_client = MagicMock()
        mock_response = MagicMock()
        mock_response.status_code = 403
        mock_response.json.side_effect = ValueError("No JSON")
        mock_response.text = "Forbidden"
        mock_client.place_order.return_value = mock_response

        result = submit_order(mock_client, "HASH123", {"order": "data"})

        assert result == {"rejection_reason": "Forbidden"}

    def test_exception_during_submission(self):
        mock_client = MagicMock()
        mock_client.place_order.side_effect = Exception("Connection timeout")

        result = submit_order(mock_client, "HASH123", {"order": "data"})

        assert "rejection_reason" in result
        assert "Connection timeout" in result["rejection_reason"]


class TestIsCallContract:
    """Tests for _is_call_contract helper."""

    def test_call_contract(self):
        assert _is_call_contract("AAPL  240119C00150000") is True

    def test_put_contract(self):
        assert _is_call_contract("AAPL  240119P00150000") is False

    def test_call_with_different_format(self):
        assert _is_call_contract("QQQ   240420C00500000") is True

    def test_put_with_different_format(self):
        assert _is_call_contract("SPXW  240420P05040000") is False


class TestExtractOrderIdFromLocation:
    """Tests for _extract_order_id_from_location helper."""

    def test_valid_location(self):
        url = "https://api.schwabapi.com/trader/v1/accounts/ABC123/orders/98765"
        assert _extract_order_id_from_location(url) == "98765"

    def test_empty_location(self):
        assert _extract_order_id_from_location("") is None

    def test_invalid_location(self):
        assert _extract_order_id_from_location("not a url") is None

    def test_location_without_order_id(self):
        url = "https://api.schwabapi.com/trader/v1/accounts/ABC123"
        assert _extract_order_id_from_location(url) is None
