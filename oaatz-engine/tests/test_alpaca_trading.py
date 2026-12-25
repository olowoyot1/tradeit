from decimal import Decimal

import pytest

from app.alpaca_trading import AlpacaTradingError, calculate_position_size


def test_position_size_respects_risk_budget():
    qty = calculate_position_size(
        Decimal("10000"), Decimal("100"), Decimal("99")
    )
    assert qty == Decimal("25.000000")
    assert qty * Decimal("1") == Decimal("25")


def test_position_size_respects_ten_percent_allocation_cap():
    qty = calculate_position_size(
        Decimal("10000"), Decimal("100"), Decimal("99.99")
    )
    assert qty == Decimal("10.000000")


@pytest.mark.parametrize(
    "equity,entry,stop",
    [
        (Decimal("0"), Decimal("100"), Decimal("99")),
        (Decimal("10000"), Decimal("0"), Decimal("99")),
        (Decimal("10000"), Decimal("100"), Decimal("100")),
        (Decimal("10000"), Decimal("100"), Decimal("101")),
    ],
)
def test_invalid_inputs_are_rejected(equity, entry, stop):
    with pytest.raises(AlpacaTradingError):
        calculate_position_size(equity, entry, stop)
