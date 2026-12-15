import asyncio

from app.main import risk_policy


def test_live_trading_is_disabled_in_policy():
    policy = asyncio.run(risk_policy())
    assert policy['live_execution_enabled'] is False
    assert policy['withdrawals_allowed'] is False
    assert policy['max_leverage'] == 2.0
