from fastapi.testclient import TestClient

from app.main import app


def test_dashboard_is_served():
    response = TestClient(app).get("/")
    assert response.status_code == 200
    assert "OAATZ AI Trading Desk" in response.text
    assert "LIVE EXECUTION: DISABLED" in response.text
    assert "Markets across venues" in response.text
    assert 'value="hyperliquid"' in response.text
    assert 'value="binance"' in response.text
    assert 'value="bybit"' in response.text
    assert 'value="alpaca"' in response.text
    assert "MULTI-VENUE · PAPER ONLY" in response.text


def test_account_balances_requires_owner_session():
    response = TestClient(app).get("/account-balances")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_health_endpoint_keeps_live_execution_disabled():
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json()["read_only"] is True
    assert response.json()["live_execution_enabled"] is False
