from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.backtesting import BacktestBar, BacktestRequest, replay_backtest
from app.main import app


def bars_with_signal(*, exit_candle=None):
    start = datetime(2025, 1, 1, tzinfo=UTC)
    closes = [100.0] * 24 + [103.0, 103.0]
    bars = []
    for index, close in enumerate(closes):
        high = close * 1.001
        low = close * 0.999
        if index == 26 and exit_candle:
            high, low = exit_candle
        bars.append(
            BacktestBar(
                timestamp=start + timedelta(hours=index),
                open=close,
                high=high,
                low=low,
                close=close,
                daily_notional_volume_usd=20_000_000,
                funding_rate=0,
            )
        )
    if exit_candle:
        bars.append(
            BacktestBar(
                timestamp=start + timedelta(hours=26),
                open=103.0,
                high=exit_candle[0],
                low=exit_candle[1],
                close=102.0,
                daily_notional_volume_usd=20_000_000,
                funding_rate=0,
            )
        )
    return bars


def test_replay_opens_only_after_two_qualifying_bars_and_closes_on_stop():
    bars = bars_with_signal(exit_candle=(103.0, 100.0))
    result = replay_backtest(
        BacktestRequest(symbol="BTC", equity_usd=180, bars=bars)
    )
    assert result["research_only"] is True
    assert result["orders_placed"] == 0
    assert result["live_execution_enabled"] is False
    assert result["bars_processed"] == 27
    assert result["trade_count"] == 1
    trade = result["trades"][0]
    assert trade["side"] == "long"
    assert trade["exit_reason"] == "stop_loss"
    assert trade["entry_reference_price"] == 103
    assert trade["net_pnl_usd"] < 0


def test_stop_takes_priority_when_stop_and_target_are_both_touched():
    bars = bars_with_signal(exit_candle=(105.0, 99.0))
    result = replay_backtest(BacktestRequest(symbol="BTC", bars=bars))
    assert result["trades"][0]["exit_reason"] == "stop_loss"


def test_replay_rejects_non_contiguous_or_out_of_order_bars():
    bars = bars_with_signal()
    bars[2] = bars[2].model_copy(update={"timestamp": bars[1].timestamp})
    with pytest.raises(ValueError, match="in strictly increasing"):
        replay_backtest(BacktestRequest(symbol="BTC", bars=bars))

    bars = bars_with_signal()
    bars[2] = bars[2].model_copy(update={"timestamp": bars[2].timestamp + timedelta(minutes=1)})
    with pytest.raises(ValueError, match="contiguous one-hour"):
        replay_backtest(BacktestRequest(symbol="BTC", bars=bars))


def test_candles_must_have_timezone_and_coherent_ohlc():
    with pytest.raises(ValidationError, match="timezone"):
        BacktestBar(
            timestamp=datetime(2025, 1, 1),
            open=100,
            high=101,
            low=99,
            close=100,
            daily_notional_volume_usd=1_000_000,
            funding_rate=0,
        )
    with pytest.raises(ValidationError, match="high must"):
        BacktestBar(
            timestamp=datetime(2025, 1, 1, tzinfo=UTC),
            open=100,
            high=99,
            low=98,
            close=100,
            daily_notional_volume_usd=1_000_000,
            funding_rate=0,
        )


def test_backtest_rejects_excessive_or_insufficient_history():
    with pytest.raises(ValidationError, match="at least 25 items"):
        BacktestRequest(symbol="BTC", bars=bars_with_signal()[:24])


def test_research_backtest_api_is_paper_only():
    client = TestClient(app)
    response = client.post(
        "/research/backtest",
        json={
            "symbol": "BTC",
            "bars": [bar.model_dump(mode="json") for bar in bars_with_signal(exit_candle=(103, 100))],
        },
    )
    assert response.status_code == 200
    result = response.json()
    assert result["research_only"] is True
    assert result["orders_placed"] == 0
    assert result["live_execution_enabled"] is False
    assert result["trade_count"] == 1
