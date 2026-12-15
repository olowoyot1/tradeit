import pytest

from app.lifecycle import OpenPaperPositionRequest, prepare_open


def test_open_position_sizes_to_quarter_percent_risk_and_two_x_cap():
    req = OpenPaperPositionRequest(
        client_trade_id="test-1", symbol="BTC", side="long",
        entry_price=100, stop_price=99, target_price=103, equity_usd=10_000,
    )
    result = prepare_open(req)
    assert result["stop_risk_usd"] <= 25
    assert result["effective_leverage"] <= 2
    assert result["quantity"] > 0


def test_open_position_rejects_invalid_long_levels():
    req = OpenPaperPositionRequest(
        client_trade_id="test-2", symbol="BTC", side="long",
        entry_price=100, stop_price=101, target_price=103, equity_usd=10_000,
    )
    with pytest.raises(ValueError, match="For a long"):
        prepare_open(req)


def test_open_position_rejects_invalid_short_levels():
    req = OpenPaperPositionRequest(
        client_trade_id="test-3", symbol="BTC", side="short",
        entry_price=100, stop_price=99, target_price=95, equity_usd=10_000,
    )
    with pytest.raises(ValueError, match="For a short"):
        prepare_open(req)
