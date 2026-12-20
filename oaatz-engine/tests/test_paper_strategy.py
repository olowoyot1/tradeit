from datetime import UTC, datetime, timedelta

import pytest

from app.paper_strategy import (
    MAX_ADVERSE_ENTRY_DRIFT_PCT,
    MIN_CONFIDENCE,
    adverse_entry_drift_pct,
    entry_candidates,
    entry_levels,
    exit_reason,
)


def market(**overrides):
    values = {
        "dex": "native",
        "coin": "BTC",
        "eligible_for_research": True,
        "mark_price": 105.0,
        "previous_day_price": 100.0,
        "daily_notional_volume_usd": 20_000_000,
        "funding_rate": -0.0001,
    }
    values.update(overrides)
    return values


def test_entry_candidates_require_eligible_market_and_minimum_confidence():
    candidates = entry_candidates(
        [
            market(),
            market(dex="thin", coin="THIN", eligible_for_research=False),
            market(dex="slow", coin="SLOW", mark_price=101.0),
        ]
    )
    assert candidates
    assert candidates[0]["symbol"] == "BTC"
    assert candidates[0]["confidence_score"] >= MIN_CONFIDENCE
    assert all(candidate["auto_trade_eligible"] is False for candidate in candidates)


def test_entry_levels_and_drift_are_directional():
    assert entry_levels(100, "long") == (99, 102)
    assert entry_levels(100, "short") == (101, 98)
    assert adverse_entry_drift_pct(100, 100.2, "long") == pytest.approx(0.2)
    assert adverse_entry_drift_pct(100, 99.8, "short") == pytest.approx(0.2)
    assert adverse_entry_drift_pct(100, 99.8, "long") == 0
    assert MAX_ADVERSE_ENTRY_DRIFT_PCT == 0.25


def test_exit_rules_prioritize_stop_then_target_then_time():
    now = datetime.now(UTC)
    position = {
        "side": "long",
        "stop_price": 99,
        "target_price": 102,
        "opened_at": now - timedelta(hours=25),
    }
    assert exit_reason(position, 98, now) == "stop_loss"
    assert exit_reason(position, 103, now) == "take_profit"
    assert exit_reason(position, 100, now) == "time_stop"
    assert (
        exit_reason({**position, "opened_at": now - timedelta(hours=2)}, 100, now)
        is None
    )


def test_short_exit_rules_use_opposite_price_direction():
    position = {
        "side": "short",
        "stop_price": 101,
        "target_price": 98,
        "opened_at": datetime.now(UTC),
    }
    assert exit_reason(position, 102) == "stop_loss"
    assert exit_reason(position, 97) == "take_profit"
