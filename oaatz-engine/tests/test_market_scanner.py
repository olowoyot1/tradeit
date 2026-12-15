import httpx

from app.market_scanner import dex_names, is_retryable_request_error, market_rows


def test_dex_names_includes_native_and_deduplicates_hip3():
    assert dex_names([{"name": "xyz"}, {"name": "xyz"}, {"name": "abc"}]) == ["", "xyz", "abc"]


def test_market_rows_marks_low_volume_market_ineligible():
    result = [
        {"universe": [{"name": "BTC"}]},
        [{"markPx": "100", "midPx": "100", "prevDayPx": "98",
          "dayNtlVlm": "500000", "funding": "0.0001", "openInterest": "20"}],
    ]
    rows = market_rows("", result)
    assert rows[0]["coin"] == "BTC"
    assert rows[0]["dex"] == "native"
    assert rows[0]["eligible_for_research"] is False
    assert "daily_volume_below_threshold" in rows[0]["eligibility_reasons"]


def test_market_rows_accepts_liquid_market_with_valid_funding():
    result = [
        {"universe": [{"name": "ETH"}]},
        [{"markPx": "3000", "midPx": "3001", "prevDayPx": "2900",
          "dayNtlVlm": "5000000", "funding": "0.0001", "openInterest": "100"}],
    ]
    rows = market_rows("dex1", result)
    assert rows[0]["eligible_for_research"] is True
    assert rows[0]["dex"] == "dex1"


def test_market_rows_rejects_universe_context_mismatch():
    import pytest
    with pytest.raises(ValueError, match="count mismatch"):
        market_rows("", [{"universe": [{"name": "BTC"}]}, []])



def test_transient_network_errors_are_retryable():
    assert is_retryable_request_error(httpx.ConnectError("DNS lookup failed"))
    assert is_retryable_request_error(httpx.ReadTimeout("request timed out"))


def test_temporary_http_statuses_are_retryable():
    request = httpx.Request("POST", "https://example.test/info")
    for status in (408, 425, 429, 500, 502, 503, 504):
        response = httpx.Response(status, request=request)
        assert is_retryable_request_error(httpx.HTTPStatusError("temporary", request=request, response=response))


def test_permanent_http_statuses_are_not_retryable():
    request = httpx.Request("POST", "https://example.test/info")
    response = httpx.Response(400, request=request)
    assert not is_retryable_request_error(httpx.HTTPStatusError("bad request", request=request, response=response))
