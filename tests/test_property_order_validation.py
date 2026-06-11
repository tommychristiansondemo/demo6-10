"""Property-based tests for order parameter validation completeness.

**Validates: Requirements 5.10**

Property 2: Place order parameter validation completeness
- For any combination of place_order parameters, if any parameter is invalid,
  the tool shall return an error listing ALL invalid parameters without submitting to Schwab.
"""

from hypothesis import given, settings, assume
from hypothesis import strategies as st

from mcp_server.orders import validate_order_params


# --- Strategies for valid parameters ---

valid_symbols = st.text(
    alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")),
    min_size=1,
    max_size=10,
)

valid_spread_types = st.sampled_from(["debit", "credit"])

valid_leg_contracts = st.text(
    alphabet=st.characters(whitelist_categories=("Lu", "Nd", "Zs")),
    min_size=1,
    max_size=30,
).filter(lambda x: x.strip() != "")

valid_num_contracts = st.integers(min_value=1, max_value=100)

valid_limit_prices = st.floats(
    min_value=0.01, max_value=999999.99, allow_nan=False, allow_infinity=False
)


# --- Strategies for invalid parameters ---

invalid_symbols = st.one_of(
    st.just(""),
    st.just("   "),
    st.just(None),
)

invalid_spread_types = st.one_of(
    st.just(""),
    st.just(None),
    st.text(min_size=1, max_size=20).filter(lambda x: x not in ("debit", "credit")),
)

invalid_long_legs = st.one_of(
    st.just(""),
    st.just("   "),
    st.just(None),
)

invalid_short_legs = st.one_of(
    st.just(""),
    st.just("   "),
    st.just(None),
)

invalid_num_contracts = st.one_of(
    st.just(None),
    st.integers(max_value=0),
    st.integers(min_value=101),
)

invalid_limit_prices = st.one_of(
    st.just(None),
    st.floats(max_value=0.009, allow_nan=False, allow_infinity=False),
    st.floats(min_value=1000000.0, allow_nan=False, allow_infinity=False, allow_subnormal=False),
)


class TestPropertyOrderValidationCompleteness:
    """Property 2: Place order parameter validation completeness.

    **Validates: Requirements 5.10**
    """

    @settings(max_examples=100)
    @given(
        symbol=valid_symbols,
        spread_type=valid_spread_types,
        long_leg=valid_leg_contracts,
        short_leg=valid_leg_contracts,
        num_contracts=valid_num_contracts,
        limit_price=valid_limit_prices,
    )
    def test_valid_params_return_no_violations(
        self, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price
    ):
        """All valid parameters should produce an empty violations list."""
        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )
        assert violations == [], f"Expected no violations for valid params, got: {violations}"

    @settings(max_examples=100)
    @given(
        symbol=invalid_symbols,
        spread_type=valid_spread_types,
        long_leg=valid_leg_contracts,
        short_leg=valid_leg_contracts,
        num_contracts=valid_num_contracts,
        limit_price=valid_limit_prices,
    )
    def test_invalid_symbol_detected(
        self, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price
    ):
        """An invalid symbol should always produce a violation mentioning 'symbol'."""
        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )
        assert len(violations) >= 1
        assert any("symbol" in v for v in violations), (
            f"Expected violation for symbol, got: {violations}"
        )

    @settings(max_examples=100)
    @given(
        symbol=valid_symbols,
        spread_type=invalid_spread_types,
        long_leg=valid_leg_contracts,
        short_leg=valid_leg_contracts,
        num_contracts=valid_num_contracts,
        limit_price=valid_limit_prices,
    )
    def test_invalid_spread_type_detected(
        self, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price
    ):
        """An invalid spread_type should always produce a violation mentioning 'spread_type'."""
        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )
        assert len(violations) >= 1
        assert any("spread_type" in v for v in violations), (
            f"Expected violation for spread_type, got: {violations}"
        )

    @settings(max_examples=100)
    @given(
        symbol=valid_symbols,
        spread_type=valid_spread_types,
        long_leg=invalid_long_legs,
        short_leg=valid_leg_contracts,
        num_contracts=valid_num_contracts,
        limit_price=valid_limit_prices,
    )
    def test_invalid_long_leg_detected(
        self, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price
    ):
        """An invalid long_leg should always produce a violation mentioning 'long_leg'."""
        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )
        assert len(violations) >= 1
        assert any("long_leg" in v for v in violations), (
            f"Expected violation for long_leg, got: {violations}"
        )

    @settings(max_examples=100)
    @given(
        symbol=valid_symbols,
        spread_type=valid_spread_types,
        long_leg=valid_leg_contracts,
        short_leg=invalid_short_legs,
        num_contracts=valid_num_contracts,
        limit_price=valid_limit_prices,
    )
    def test_invalid_short_leg_detected(
        self, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price
    ):
        """An invalid short_leg should always produce a violation mentioning 'short_leg'."""
        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )
        assert len(violations) >= 1
        assert any("short_leg" in v for v in violations), (
            f"Expected violation for short_leg, got: {violations}"
        )

    @settings(max_examples=100)
    @given(
        symbol=valid_symbols,
        spread_type=valid_spread_types,
        long_leg=valid_leg_contracts,
        short_leg=valid_leg_contracts,
        num_contracts=invalid_num_contracts,
        limit_price=valid_limit_prices,
    )
    def test_invalid_num_contracts_detected(
        self, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price
    ):
        """An invalid num_contracts should always produce a violation mentioning 'num_contracts'."""
        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )
        assert len(violations) >= 1
        assert any("num_contracts" in v for v in violations), (
            f"Expected violation for num_contracts, got: {violations}"
        )

    @settings(max_examples=100)
    @given(
        symbol=valid_symbols,
        spread_type=valid_spread_types,
        long_leg=valid_leg_contracts,
        short_leg=valid_leg_contracts,
        num_contracts=valid_num_contracts,
        limit_price=invalid_limit_prices,
    )
    def test_invalid_limit_price_detected(
        self, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price
    ):
        """An invalid limit_price should always produce a violation mentioning 'limit_price'."""
        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )
        assert len(violations) >= 1
        assert any("limit_price" in v for v in violations), (
            f"Expected violation for limit_price, got: {violations}"
        )

    @settings(max_examples=100)
    @given(
        symbol=invalid_symbols,
        spread_type=invalid_spread_types,
        long_leg=invalid_long_legs,
        short_leg=invalid_short_legs,
        num_contracts=invalid_num_contracts,
        limit_price=invalid_limit_prices,
    )
    def test_all_invalid_params_reports_all_violations(
        self, symbol, spread_type, long_leg, short_leg, num_contracts, limit_price
    ):
        """When ALL parameters are invalid, the violations list must contain
        errors for ALL of them (completeness property).
        """
        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )
        # Must report at least one violation per invalid parameter
        assert len(violations) >= 5, (
            f"Expected at least 5 violations (one per invalid param), got {len(violations)}: {violations}"
        )
        # Verify each parameter has a corresponding violation
        violation_text = " ".join(violations)
        assert "symbol" in violation_text, "Missing violation for symbol"
        assert "spread_type" in violation_text, "Missing violation for spread_type"
        assert "long_leg" in violation_text, "Missing violation for long_leg"
        assert "short_leg" in violation_text, "Missing violation for short_leg"
        assert "num_contracts" in violation_text, "Missing violation for num_contracts"
        assert "limit_price" in violation_text, "Missing violation for limit_price"

    @settings(max_examples=100)
    @given(
        # Generate a random subset of params to be invalid
        make_symbol_invalid=st.booleans(),
        make_spread_type_invalid=st.booleans(),
        make_long_leg_invalid=st.booleans(),
        make_short_leg_invalid=st.booleans(),
        make_num_contracts_invalid=st.booleans(),
        make_limit_price_invalid=st.booleans(),
        # Valid values as base
        valid_symbol=valid_symbols,
        valid_spread=valid_spread_types,
        valid_long=valid_leg_contracts,
        valid_short=valid_leg_contracts,
        valid_contracts=valid_num_contracts,
        valid_price=valid_limit_prices,
    )
    def test_random_invalid_subset_reports_all_invalid_params(
        self,
        make_symbol_invalid,
        make_spread_type_invalid,
        make_long_leg_invalid,
        make_short_leg_invalid,
        make_num_contracts_invalid,
        make_limit_price_invalid,
        valid_symbol,
        valid_spread,
        valid_long,
        valid_short,
        valid_contracts,
        valid_price,
    ):
        """For any random subset of invalid params, ALL invalid ones must be reported."""
        # At least one parameter must be invalid for this test
        assume(
            make_symbol_invalid
            or make_spread_type_invalid
            or make_long_leg_invalid
            or make_short_leg_invalid
            or make_num_contracts_invalid
            or make_limit_price_invalid
        )

        symbol = "" if make_symbol_invalid else valid_symbol
        spread_type = "butterfly" if make_spread_type_invalid else valid_spread
        long_leg = "" if make_long_leg_invalid else valid_long
        short_leg = "" if make_short_leg_invalid else valid_short
        num_contracts = 0 if make_num_contracts_invalid else valid_contracts
        limit_price = 0.0 if make_limit_price_invalid else valid_price

        violations = validate_order_params(
            symbol=symbol,
            spread_type=spread_type,
            long_leg=long_leg,
            short_leg=short_leg,
            num_contracts=num_contracts,
            limit_price=limit_price,
        )

        # Must have at least one violation
        assert len(violations) >= 1

        # Count expected violations
        expected_count = sum([
            make_symbol_invalid,
            make_spread_type_invalid,
            make_long_leg_invalid,
            make_short_leg_invalid,
            make_num_contracts_invalid,
            make_limit_price_invalid,
        ])
        assert len(violations) >= expected_count, (
            f"Expected at least {expected_count} violations, got {len(violations)}: {violations}"
        )

        # Check that each invalid param is mentioned
        violation_text = " ".join(violations)
        if make_symbol_invalid:
            assert "symbol" in violation_text, f"Missing symbol violation in: {violations}"
        if make_spread_type_invalid:
            assert "spread_type" in violation_text, f"Missing spread_type violation in: {violations}"
        if make_long_leg_invalid:
            assert "long_leg" in violation_text, f"Missing long_leg violation in: {violations}"
        if make_short_leg_invalid:
            assert "short_leg" in violation_text, f"Missing short_leg violation in: {violations}"
        if make_num_contracts_invalid:
            assert "num_contracts" in violation_text, f"Missing num_contracts violation in: {violations}"
        if make_limit_price_invalid:
            assert "limit_price" in violation_text, f"Missing limit_price violation in: {violations}"
