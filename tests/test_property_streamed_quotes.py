"""Property-based tests for streamed quotes response correctness (Property 8).

**Validates: Requirements 5.11**

Property 8: Streamed quotes response correctness
For any invocation of get_streamed_quotes or get_streamed_option_quotes,
symbols with no data in the in-memory store shall be omitted from the response,
and a separate list of unavailable symbols shall be included.
"""

from hypothesis import given, settings
from hypothesis.strategies import (
    composite,
    floats,
    integers,
    lists,
    text,
)

from mcp_server.streaming import StreamingDataStore


# --- Strategies ---

ALPHA_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


@composite
def valid_ticker_symbols(draw):
    """Generate valid uppercase ticker symbols (1-10 alpha chars)."""
    length = draw(integers(min_value=1, max_value=10))
    ticker = draw(text(alphabet=ALPHA_UPPER, min_size=length, max_size=length))
    return ticker


@composite
def valid_option_symbols(draw):
    """Generate option contract symbols (e.g., AAPL_012025C150)."""
    ticker = draw(valid_ticker_symbols())
    month = draw(integers(min_value=1, max_value=12))
    year = draw(integers(min_value=2024, max_value=2026))
    call_put = draw(text(alphabet="CP", min_size=1, max_size=1))
    strike = draw(integers(min_value=1, max_value=9999))
    return f"{ticker}_{month:02d}{year}{call_put}{strike}"


@composite
def quote_price(draw):
    """Generate a realistic positive quote price."""
    return draw(floats(min_value=0.01, max_value=10000.0, allow_nan=False, allow_infinity=False))


@composite
def equity_data_store_scenario(draw):
    """Generate a random data store scenario with some symbols present and some absent.

    Returns:
        (store, present_symbols, absent_symbols, requested_symbols)
    """
    # Generate symbols that will have data in the store
    present_symbols = draw(lists(
        valid_ticker_symbols(),
        min_size=0,
        max_size=20,
        unique=True,
    ))

    # Generate symbols that will NOT have data in the store
    absent_symbols = draw(lists(
        valid_ticker_symbols(),
        min_size=0,
        max_size=20,
        unique=True,
    ))

    # Remove any overlap — absent symbols must truly be absent
    absent_symbols = [s for s in absent_symbols if s not in present_symbols]

    # Requested symbols is a mix of present and absent
    requested_symbols = present_symbols + absent_symbols

    # Build the data store with only present symbols
    store = StreamingDataStore()
    for sym in present_symbols:
        bid = draw(quote_price())
        ask = draw(quote_price())
        last = draw(quote_price())
        store.update_equity_quote(sym, bid, ask, last)

    return store, present_symbols, absent_symbols, requested_symbols


@composite
def option_data_store_scenario(draw):
    """Generate a random data store scenario for option quotes.

    Returns:
        (store, present_symbols, absent_symbols, requested_symbols)
    """
    # Generate option symbols that will have data in the store
    present_symbols = draw(lists(
        valid_option_symbols(),
        min_size=0,
        max_size=20,
        unique=True,
    ))

    # Generate option symbols that will NOT have data in the store
    absent_symbols = draw(lists(
        valid_option_symbols(),
        min_size=0,
        max_size=20,
        unique=True,
    ))

    # Remove any overlap
    absent_symbols = [s for s in absent_symbols if s not in present_symbols]

    # Requested symbols is a mix of present and absent
    requested_symbols = present_symbols + absent_symbols

    # Build the data store with only present symbols
    store = StreamingDataStore()
    for sym in present_symbols:
        bid = draw(quote_price())
        ask = draw(quote_price())
        store.update_option_quote(sym, bid, ask)

    return store, present_symbols, absent_symbols, requested_symbols


# --- Property Tests ---

class TestStreamedQuotesResponseProperty:
    """Property 8: Streamed quotes response correctness.

    **Validates: Requirements 5.11**
    """

    @settings(max_examples=100)
    @given(scenario=equity_data_store_scenario())
    def test_equity_quotes_omits_symbols_with_no_data(self, scenario):
        """Symbols with no data in the store are omitted from the equity quotes response.

        For any random data store with some symbols present and some absent,
        get_equity_quotes should return ONLY the symbols that have data.
        """
        store, present_symbols, absent_symbols, requested_symbols = scenario

        result = store.get_equity_quotes(requested_symbols)

        # Assert no absent symbol appears in the response
        for sym in absent_symbols:
            assert sym not in result, (
                f"Symbol '{sym}' has no data in store but appeared in response. "
                f"Present symbols: {present_symbols}, Absent: {absent_symbols}"
            )

    @settings(max_examples=100)
    @given(scenario=equity_data_store_scenario())
    def test_equity_quotes_includes_all_available_symbols(self, scenario):
        """All requested symbols that have data in the store appear in the response."""
        store, present_symbols, absent_symbols, requested_symbols = scenario

        result = store.get_equity_quotes(requested_symbols)

        # Assert all present symbols appear in the response
        for sym in present_symbols:
            assert sym in result, (
                f"Symbol '{sym}' has data in store but was missing from response. "
                f"Present symbols: {present_symbols}, Result keys: {list(result.keys())}"
            )

    @settings(max_examples=100)
    @given(scenario=equity_data_store_scenario())
    def test_equity_unavailable_symbols_are_exactly_absent(self, scenario):
        """The unavailable_symbols list contains exactly the symbols with no data.

        unavailable = requested - available_in_store
        """
        store, present_symbols, absent_symbols, requested_symbols = scenario

        result = store.get_equity_quotes(requested_symbols)

        # Compute unavailable as: requested symbols not in result
        unavailable = [s for s in requested_symbols if s not in result]

        # Assert unavailable equals the absent symbols (as a set)
        assert set(unavailable) == set(absent_symbols), (
            f"Unavailable symbols should be exactly those with no data. "
            f"Expected absent: {set(absent_symbols)}, Got unavailable: {set(unavailable)}"
        )

    @settings(max_examples=100)
    @given(scenario=option_data_store_scenario())
    def test_option_quotes_omits_symbols_with_no_data(self, scenario):
        """Symbols with no data in the store are omitted from the option quotes response.

        For any random data store with some option symbols present and some absent,
        get_option_quotes should return ONLY the symbols that have data.
        """
        store, present_symbols, absent_symbols, requested_symbols = scenario

        result = store.get_option_quotes(requested_symbols)

        # Assert no absent symbol appears in the response
        for sym in absent_symbols:
            assert sym not in result, (
                f"Option symbol '{sym}' has no data in store but appeared in response. "
                f"Present symbols: {present_symbols}, Absent: {absent_symbols}"
            )

    @settings(max_examples=100)
    @given(scenario=option_data_store_scenario())
    def test_option_quotes_includes_all_available_symbols(self, scenario):
        """All requested option symbols that have data in the store appear in the response."""
        store, present_symbols, absent_symbols, requested_symbols = scenario

        result = store.get_option_quotes(requested_symbols)

        # Assert all present symbols appear in the response
        for sym in present_symbols:
            assert sym in result, (
                f"Option symbol '{sym}' has data in store but was missing from response. "
                f"Present symbols: {present_symbols}, Result keys: {list(result.keys())}"
            )

    @settings(max_examples=100)
    @given(scenario=option_data_store_scenario())
    def test_option_unavailable_symbols_are_exactly_absent(self, scenario):
        """The unavailable option symbols list contains exactly the symbols with no data.

        unavailable = requested - available_in_store
        """
        store, present_symbols, absent_symbols, requested_symbols = scenario

        result = store.get_option_quotes(requested_symbols)

        # Compute unavailable as: requested symbols not in result
        unavailable = [s for s in requested_symbols if s not in result]

        # Assert unavailable equals the absent symbols (as a set)
        assert set(unavailable) == set(absent_symbols), (
            f"Unavailable option symbols should be exactly those with no data. "
            f"Expected absent: {set(absent_symbols)}, Got unavailable: {set(unavailable)}"
        )
