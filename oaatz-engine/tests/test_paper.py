import pytest

from app.paper import PaperTradeRequest, simulate_round_trip


def request(**overrides):
    values = {
        "symbol": "BTC",
        "side": "long",
        "entry_price": 100,
        "stop_price": 99,
        "target_price": 103,
        "exit_price": 102,
        "equity_usd": 10_000,
    }
    values.update(overrides)
    return PaperTradeRequest(**values)


def test_long_round_trip_includes_fees_and_adverse_slippage():
    result = simulate_round_trip(request())
    assert result["mode"] == "paper"
    assert result["quantity"] == 25
    assert result["estimated_stop_risk_usd"] == 25
    assert result["estimated_fees_usd"] > 0
    assert result["net_pnl_usd"] < result["gross_pnl_usd"]
    assert result["orders_placed"] == 0
    assert result["live_execution_enabled"] is False


def test_position_size_is_capped_at_two_times_equity():
    result = simulate_round_trip(
        request(entry_price=100, stop_price=99.99, target_price=101, exit_price=100.5, equity_usd=1000)
    )
    assert result["effective_leverage"] <= 2
    assert result["notional_usd"] <= 2000


def test_short_trade_uses_short_directional_pnl():
    result = simulate_round_trip(
        request(side="short", entry_price=100, stop_price=102, target_price=95, exit_price=98)
    )
    assert result["net_pnl_usd"] > 0


def test_long_requires_stop_entry_target_ordering():
    with pytest.raises(ValueError, match="For a long"):
        simulate_round_trip(request(stop_price=101))


def test_daily_loss_stop_blocks_trade_that_would_breach_limit():
    with pytest.raises(ValueError, match="breach the daily loss stop"):
        simulate_round_trip(request(daily_realized_loss_usd=90))


def test_daily_loss_stop_blocks_new_trade_when_already_reached():
    with pytest.raises(ValueError, match="has been reached"):
        simulate_round_trip(request(daily_realized_loss_usd=100))
