"""Property-based test for ITM option selection correctness (Property 1).

**Validates: Requirements 4.2, 4.3**

Property 1: Option chain ITM selection correctness
For any equity symbol with a valid option chain, the selected ITM calls shall have
strike prices below the current stock price ordered by decreasing strike (least
intrinsic value first), and the selected ITM puts shall have strike prices above
the current stock price ordered by increasing strike (least intrinsic value first),
with at most 3 of each.
"""

from hypothesis import given, settings, assume
from hypothesis import strategies as st

from mcp_server.watchlist import select_itm_options


# --- Strategies ---

# Positive floats for current price (avoid zero which has no ITM contracts)
current_price_strategy = st.floats(min_value=0.01, max_value=100_000.0, allow_nan=False, allow_infinity=False)

# Strike prices as positive floats
strike_price_strategy = st.floats(min_value=0.01, max_value=100_000.0, allow_nan=False, allow_infinity=False)


@st.composite
def option_chain_strategy(draw):
    """Generate a random option chain matching the expected format.

    Generates random strikes with contract info for both calls and puts
    across one or more expiration dates. Uses unique strike keys (repr) to
    avoid symbol collisions from float rounding.
    """
    current_price = draw(current_price_strategy)

    # Generate 0-20 unique strike prices for calls
    num_call_strikes = draw(st.integers(min_value=0, max_value=20))
    call_strikes = draw(
        st.lists(
            strike_price_strategy, min_size=num_call_strikes, max_size=num_call_strikes,
            unique_by=lambda x: repr(x),
        )
    )

    # Generate 0-20 unique strike prices for puts
    num_put_strikes = draw(st.integers(min_value=0, max_value=20))
    put_strikes = draw(
        st.lists(
            strike_price_strategy, min_size=num_put_strikes, max_size=num_put_strikes,
            unique_by=lambda x: repr(x),
        )
    )

    # Generate 1-3 expiration dates
    num_expirations = draw(st.integers(min_value=1, max_value=3))
    expirations = [f"2024-0{i+1}-19:{i+1}" for i in range(num_expirations)]

    # Build callExpDateMap - use repr(strike) for unique symbol names
    call_exp_date_map = {}
    for exp in expirations:
        strikes_map = {}
        for strike in call_strikes:
            strike_str = repr(strike)
            symbol = f"SYM_{exp[:7]}_C{strike_str}"
            strikes_map[strike_str] = [{"symbol": symbol}]
        call_exp_date_map[exp] = strikes_map

    # Build putExpDateMap - use repr(strike) for unique symbol names
    put_exp_date_map = {}
    for exp in expirations:
        strikes_map = {}
        for strike in put_strikes:
            strike_str = repr(strike)
            symbol = f"SYM_{exp[:7]}_P{strike_str}"
            strikes_map[strike_str] = [{"symbol": symbol}]
        put_exp_date_map[exp] = strikes_map

    chain = {
        "callExpDateMap": call_exp_date_map,
        "putExpDateMap": put_exp_date_map,
    }

    return chain, current_price


@settings(max_examples=200)
@given(data=option_chain_strategy())
def test_itm_calls_have_strike_below_current_price(data):
    """ITM calls must have strike prices strictly below the current stock price.

    **Validates: Requirements 4.2, 4.3**
    """
    chain, current_price = data

    calls, _ = select_itm_options(chain, current_price)

    # All returned call symbols correspond to strikes < current_price
    # Verify by checking that each call symbol references a strike below current price
    call_map = chain.get("callExpDateMap", {})
    all_call_entries = []
    for _exp, strikes in call_map.items():
        for strike_str, contracts in strikes.items():
            strike = float(strike_str)
            for contract in contracts:
                symbol = contract.get("symbol", "")
                if symbol and symbol in calls:
                    all_call_entries.append((strike, symbol))

    for strike, symbol in all_call_entries:
        assert strike < current_price, (
            f"ITM call {symbol} has strike {strike} which is not below current price {current_price}"
        )


@settings(max_examples=200)
@given(data=option_chain_strategy())
def test_itm_calls_ordered_by_decreasing_strike(data):
    """ITM calls must be ordered by decreasing strike (least intrinsic value first).

    **Validates: Requirements 4.2, 4.3**
    """
    chain, current_price = data

    calls, _ = select_itm_options(chain, current_price)

    if len(calls) <= 1:
        return  # Nothing to check for ordering with 0 or 1 result

    # Extract strikes for the returned call symbols in order
    call_map = chain.get("callExpDateMap", {})
    symbol_to_strike = {}
    for _exp, strikes in call_map.items():
        for strike_str, contracts in strikes.items():
            strike = float(strike_str)
            for contract in contracts:
                symbol = contract.get("symbol", "")
                if symbol:
                    symbol_to_strike[symbol] = strike

    call_strikes = [symbol_to_strike[s] for s in calls if s in symbol_to_strike]

    # Verify decreasing order (each strike >= next one)
    for i in range(len(call_strikes) - 1):
        assert call_strikes[i] >= call_strikes[i + 1], (
            f"ITM calls not in decreasing strike order: {call_strikes}"
        )


@settings(max_examples=200)
@given(data=option_chain_strategy())
def test_itm_calls_max_3(data):
    """At most 3 ITM calls shall be returned.

    **Validates: Requirements 4.2, 4.3**
    """
    chain, current_price = data

    calls, _ = select_itm_options(chain, current_price)

    assert len(calls) <= 3, f"More than 3 ITM calls returned: {len(calls)}"


@settings(max_examples=200)
@given(data=option_chain_strategy())
def test_itm_puts_have_strike_above_current_price(data):
    """ITM puts must have strike prices strictly above the current stock price.

    **Validates: Requirements 4.2, 4.3**
    """
    chain, current_price = data

    _, puts = select_itm_options(chain, current_price)

    # All returned put symbols correspond to strikes > current_price
    put_map = chain.get("putExpDateMap", {})
    all_put_entries = []
    for _exp, strikes in put_map.items():
        for strike_str, contracts in strikes.items():
            strike = float(strike_str)
            for contract in contracts:
                symbol = contract.get("symbol", "")
                if symbol and symbol in puts:
                    all_put_entries.append((strike, symbol))

    for strike, symbol in all_put_entries:
        assert strike > current_price, (
            f"ITM put {symbol} has strike {strike} which is not above current price {current_price}"
        )


@settings(max_examples=200)
@given(data=option_chain_strategy())
def test_itm_puts_ordered_by_increasing_strike(data):
    """ITM puts must be ordered by increasing strike (least intrinsic value first).

    **Validates: Requirements 4.2, 4.3**
    """
    chain, current_price = data

    _, puts = select_itm_options(chain, current_price)

    if len(puts) <= 1:
        return  # Nothing to check for ordering with 0 or 1 result

    # Extract strikes for the returned put symbols in order
    put_map = chain.get("putExpDateMap", {})
    symbol_to_strike = {}
    for _exp, strikes in put_map.items():
        for strike_str, contracts in strikes.items():
            strike = float(strike_str)
            for contract in contracts:
                symbol = contract.get("symbol", "")
                if symbol:
                    symbol_to_strike[symbol] = strike

    put_strikes = [symbol_to_strike[s] for s in puts if s in symbol_to_strike]

    # Verify increasing order (each strike <= next one)
    for i in range(len(put_strikes) - 1):
        assert put_strikes[i] <= put_strikes[i + 1], (
            f"ITM puts not in increasing strike order: {put_strikes}"
        )


@settings(max_examples=200)
@given(data=option_chain_strategy())
def test_itm_puts_max_3(data):
    """At most 3 ITM puts shall be returned.

    **Validates: Requirements 4.2, 4.3**
    """
    chain, current_price = data

    _, puts = select_itm_options(chain, current_price)

    assert len(puts) <= 3, f"More than 3 ITM puts returned: {len(puts)}"


@settings(max_examples=200)
@given(data=option_chain_strategy())
def test_itm_selection_combined_properties(data):
    """Combined property: all ITM selection requirements hold simultaneously.

    - ITM calls have strike < current price, ordered by decreasing strike, max 3
    - ITM puts have strike > current price, ordered by increasing strike, max 3

    **Validates: Requirements 4.2, 4.3**
    """
    chain, current_price = data

    calls, puts = select_itm_options(chain, current_price)

    # Max 3 each
    assert len(calls) <= 3
    assert len(puts) <= 3

    # Build symbol -> strike mappings
    call_map = chain.get("callExpDateMap", {})
    call_symbol_to_strike = {}
    for _exp, strikes in call_map.items():
        for strike_str, contracts in strikes.items():
            strike = float(strike_str)
            for contract in contracts:
                symbol = contract.get("symbol", "")
                if symbol:
                    call_symbol_to_strike[symbol] = strike

    put_map = chain.get("putExpDateMap", {})
    put_symbol_to_strike = {}
    for _exp, strikes in put_map.items():
        for strike_str, contracts in strikes.items():
            strike = float(strike_str)
            for contract in contracts:
                symbol = contract.get("symbol", "")
                if symbol:
                    put_symbol_to_strike[symbol] = strike

    # All call strikes < current_price
    call_strikes = [call_symbol_to_strike[s] for s in calls if s in call_symbol_to_strike]
    for strike in call_strikes:
        assert strike < current_price

    # Calls in decreasing order
    for i in range(len(call_strikes) - 1):
        assert call_strikes[i] >= call_strikes[i + 1]

    # All put strikes > current_price
    put_strikes = [put_symbol_to_strike[s] for s in puts if s in put_symbol_to_strike]
    for strike in put_strikes:
        assert strike > current_price

    # Puts in increasing order
    for i in range(len(put_strikes) - 1):
        assert put_strikes[i] <= put_strikes[i + 1]
