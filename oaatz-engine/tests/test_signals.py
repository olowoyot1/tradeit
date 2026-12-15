from app.signals import generate_research_signals


def test_generates_long_and_short_watch_signals():
    markets = [
        {
            "dex": "native", "coin": "BTC", "eligible_for_research": True,
            "mark_price": 105, "previous_day_price": 100,
            "daily_notional_volume_usd": 20_000_000, "funding_rate": -0.0001,
        },
        {
            "dex": "xyz", "coin": "xyz:ETH", "eligible_for_research": True,
            "mark_price": 95, "previous_day_price": 100,
            "daily_notional_volume_usd": 10_000_000, "funding_rate": 0.0001,
        },
    ]
    signals = generate_research_signals(markets)
    assert [signal["direction"] for signal in signals] == ["long", "short"]
    assert all(signal["auto_trade_eligible"] is False for signal in signals)
    assert all(signal["live_execution_enabled"] is False for signal in signals)


def test_filters_ineligible_and_low_movement_markets():
    markets = [
        {
            "coin": "THIN", "eligible_for_research": False,
            "mark_price": 110, "previous_day_price": 100,
            "daily_notional_volume_usd": 20_000_000, "funding_rate": 0,
        },
        {
            "coin": "FLAT", "eligible_for_research": True,
            "mark_price": 100.5, "previous_day_price": 100,
            "daily_notional_volume_usd": 20_000_000, "funding_rate": 0,
        },
    ]
    assert generate_research_signals(markets) == []
