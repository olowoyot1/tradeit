#!/usr/bin/env python3
"""
Zero-dependency (standard library only) Bybit SPOT trading bot. Demo mode by default.

Strategy: long-only daily trend following on a spot pair (default BTCUSDT).
  BUY  when fast SMA > slow SMA and RSI < rsi_max
  SELL (back to USDT) otherwise
No leverage, no derivatives, no shorting.

Environment variables:
  BYBIT_KEY, BYBIT_SECRET   API key pair. Use a DEMO-TRADING key with --env demo.
  TRADING_ENABLED=0         kill switch: bot does nothing
  MAX_ORDER_USD             max USDT per buy order. REQUIRED in live (real-money) mode.
  BYBIT_HOST                optional override of the trading host
  BYBIT_PUBLIC_HOST         optional override of the market-data host

CLI:
  python trading_bot.py backtest --symbol BTCUSDT          # real public data, no keys
  python trading_bot.py backtest --synthetic               # offline test data
  python trading_bot.py fund-demo                          # add 10,000 fake USDT (demo)
  python trading_bot.py live --symbol BTCUSDT              # one demo trading step
  python trading_bot.py live --symbol BTCUSDT --env live   # REAL MONEY (be careful)

NOT financial advice. Crypto is volatile. You can lose everything you deposit.
"""
import argparse
import hashlib
import hmac
import json
import math
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal, InvalidOperation

HOSTS = {"demo": "https://api-demo.bybit.com", "live": "https://api.bybit.com"}
PUBLIC_HOST_DEFAULT = "https://api.bybit.com"
RECV_WINDOW = "5000"
USER_AGENT = "Mozilla/5.0 (compatible; simple-trading-bot/1.0)"


class BybitError(RuntimeError):
    pass


@dataclass
class Config:
    fast: int = 20
    slow: int = 100
    rsi_period: int = 14
    rsi_max: float = 75.0
    fee_bps: float = 10.0          # Bybit spot taker fee is about 0.1%
    slippage_bps: float = 5.0
    max_position_pct: float = 0.25  # never put more than 25% of equity in the position


# ----------------------------------------------------------------------------
# HTTP + Bybit V5 signing
# ----------------------------------------------------------------------------
def dec(value, default="0") -> Decimal:
    try:
        return Decimal(str(value)) if value not in (None, "") else Decimal(default)
    except InvalidOperation:
        return Decimal(default)


def _public_host() -> str:
    return os.environ.get("BYBIT_PUBLIC_HOST") or os.environ.get("BYBIT_HOST") or PUBLIC_HOST_DEFAULT


def _trade_host(env: str) -> str:
    return os.environ.get("BYBIT_HOST") or HOSTS[env]


def _send(method: str, url: str, headers: dict, data: bytes = None, timeout: int = 15) -> dict:
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw, status = r.read(), r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    except urllib.error.URLError as e:
        raise BybitError(f"Network error: {e.reason}")
    try:
        payload = json.loads(raw)
    except ValueError:
        hint = (" Bybit blocks some regions (e.g. US servers). Check the function region."
                if status in (401, 403, 451) else "")
        raise BybitError(f"HTTP {status} with non-JSON reply.{hint} Body: {raw[:100]!r}")
    if payload.get("retCode") != 0:
        raise BybitError(f"Bybit error {payload.get('retCode')}: {payload.get('retMsg')}")
    return payload.get("result") or {}


def public_get(path: str, params: dict) -> dict:
    url = f"{_public_host()}{path}?{urllib.parse.urlencode(params)}"
    return _send("GET", url, {"User-Agent": USER_AGENT})


def private_request(env: str, method: str, path: str, params: dict = None, body: dict = None) -> dict:
    key, secret = os.environ.get("BYBIT_KEY"), os.environ.get("BYBIT_SECRET")
    if not key or not secret:
        raise BybitError("Set BYBIT_KEY and BYBIT_SECRET environment variables.")
    timestamp = str(int(time.time() * 1000))
    if method == "GET":
        payload = urllib.parse.urlencode(params or {})
        url = f"{_trade_host(env)}{path}" + (f"?{payload}" if payload else "")
        data = None
    else:
        payload = json.dumps(body or {}, separators=(",", ":"))
        url, data = f"{_trade_host(env)}{path}", payload.encode()
    signature = hmac.new(secret.encode(), (timestamp + key + RECV_WINDOW + payload).encode(),
                         hashlib.sha256).hexdigest()
    headers = {
        "X-BAPI-API-KEY": key, "X-BAPI-TIMESTAMP": timestamp,
        "X-BAPI-SIGN": signature, "X-BAPI-RECV-WINDOW": RECV_WINDOW,
        "Content-Type": "application/json", "User-Agent": USER_AGENT,
    }
    return _send(method, url, headers, data)


# ----------------------------------------------------------------------------
# Market data
# ----------------------------------------------------------------------------
def get_closes(symbol: str, days: int) -> list:
    """Daily closes (oldest first), excluding today's unfinished candle."""
    today_start_ms = int(datetime.now(timezone.utc)
                         .replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    candles, end = {}, None
    while len(candles) < days + 1:
        params = {"category": "spot", "symbol": symbol, "interval": "D", "limit": 1000}
        if end is not None:
            params["end"] = end
        rows = public_get("/v5/market/kline", params).get("list") or []
        if not rows:
            break
        before = len(candles)
        for r in rows:  # [startMs, open, high, low, close, volume, turnover]
            candles[int(r[0])] = float(r[4])
        if len(candles) == before or len(rows) < 1000:
            break
        end = min(int(r[0]) for r in rows) - 1
    closed = [c for t, c in sorted(candles.items()) if t < today_start_ms]
    if not closed:
        raise BybitError(f"No candle data for {symbol}")
    return closed[-days:]


def synthetic_closes(n: int = 1500, seed: int = 7) -> list:
    rnd = random.Random(seed)
    price, out = 30000.0, []
    for i in range(n):
        drift = 0.0012 if math.sin(i / 200) > -0.2 else -0.0015
        price *= math.exp(drift + rnd.gauss(0, 0.03))
        out.append(price)
    return out


def get_lot_info(symbol: str) -> dict:
    res = public_get("/v5/market/instruments-info", {"category": "spot", "symbol": symbol})
    items = res.get("list") or []
    if not items:
        raise BybitError(f"Unknown symbol {symbol}")
    item = items[0]
    lot = item.get("lotSizeFilter") or {}
    return {
        "base_coin": item.get("baseCoin") or symbol.replace("USDT", ""),
        "step": dec(lot.get("basePrecision"), "0.000001"),
        "min_qty": dec(lot.get("minOrderQty"), "0"),
        "min_amt": dec(lot.get("minOrderAmt"), "5"),
    }


# ----------------------------------------------------------------------------
# Indicators + strategy
# ----------------------------------------------------------------------------
def sma(xs, n):
    out, run = [None] * len(xs), 0.0
    for i, x in enumerate(xs):
        run += x
        if i >= n:
            run -= xs[i - n]
        if i >= n - 1:
            out[i] = run / n
    return out


def rsi(xs, n):
    out = [None] * len(xs)
    gain = loss = 0.0
    for i in range(1, len(xs)):
        d = xs[i] - xs[i - 1]
        g, l = max(d, 0.0), max(-d, 0.0)
        if i <= n:
            gain, loss = gain + g / n, loss + l / n
        else:
            gain, loss = (gain * (n - 1) + g) / n, (loss * (n - 1) + l) / n
        if i >= n:
            out[i] = 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)
    return out


def signals(closes, cfg):
    """1 = long, 0 = cash, per bar, using only data up to that bar."""
    f, s, r = sma(closes, cfg.fast), sma(closes, cfg.slow), rsi(closes, cfg.rsi_period)
    return [1 if (s[i] is not None and r[i] is not None and f[i] > s[i] and r[i] < cfg.rsi_max)
            else 0 for i in range(len(closes))]


# ----------------------------------------------------------------------------
# Backtest (crypto trades every day, so 365 periods per year)
# ----------------------------------------------------------------------------
def _stats(rets, periods=365):
    eq, peak, mdd = 1.0, 1.0, 0.0
    for r in rets:
        eq *= 1 + r
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    n = len(rets)
    mean = sum(rets) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / max(n - 1, 1))
    years = max(n / periods, 1e-9)
    return {
        "total_return": eq - 1,
        "cagr": eq ** (1 / years) - 1 if eq > 0 else -1.0,
        "sharpe": math.sqrt(periods) * mean / sd if sd > 0 else 0.0,
        "max_drawdown": mdd,
    }


def backtest(closes, cfg):
    sig = signals(closes, cfg)
    rets = [0.0] + [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    cost_rate = (cfg.fee_bps + cfg.slippage_bps) / 10_000
    strat, pos_prev, trades, in_mkt = [], 0, 0, 0
    for i in range(len(closes)):
        pos = sig[i - 1] if i > 0 else 0  # signal at close of t-1, earns day t
        cost = cost_rate if pos != pos_prev else 0.0
        trades += pos != pos_prev
        in_mkt += pos
        strat.append(pos * rets[i] - cost)
        pos_prev = pos
    res = {"strategy": _stats(strat), "buy_hold": _stats(rets)}
    res["strategy"]["trades"] = trades
    res["strategy"]["time_in_market"] = in_mkt / len(closes)
    return res


def print_report(name, res, days):
    s, b = res["strategy"], res["buy_hold"]
    print(f"\n=== Backtest: {name} ({days} days) ===")
    print(f"{'':18}{'Strategy':>12}{'Buy&Hold':>12}")
    for key, label, pct in [("total_return", "Total return", 1), ("cagr", "CAGR", 1),
                            ("sharpe", "Sharpe", 0), ("max_drawdown", "Max drawdown", 1)]:
        fmt = (lambda v: f"{v:.1%}") if pct else (lambda v: f"{v:.2f}")
        print(f"{label:18}{fmt(s[key]):>12}{fmt(b[key]):>12}")
    print(f"{'Trades':18}{s['trades']:>12}")
    print(f"{'Time in market':18}{s['time_in_market']:>12.1%}")
    print("\nBacktests overstate live results. Run in demo mode for weeks before real money.")


# ----------------------------------------------------------------------------
# Trading
# ----------------------------------------------------------------------------
def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def get_balances(env: str, base_coin: str):
    res = private_request(env, "GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
    acct = (res.get("list") or [{}])[0]
    coins = {c.get("coin"): c for c in acct.get("coin", [])}

    def free(coin):
        row = coins.get(coin)
        return dec(row.get("walletBalance")) - dec(row.get("locked")) if row else Decimal("0")

    return dec(acct.get("totalEquity")), free("USDT"), free(base_coin)


def place_market_order(env, symbol, side, qty: Decimal, unit, tag):
    link_id = f"bot-{symbol}-{tag}-{datetime.now(timezone.utc):%Y%m%d}"[:36]  # one per day
    body = {"category": "spot", "symbol": symbol, "side": side, "orderType": "Market",
            "qty": format(qty, "f"), "marketUnit": unit, "orderLinkId": link_id}
    res = private_request(env, "POST", "/v5/order/create", body=body)
    print(f"Order accepted: {side} {format(qty, 'f')} ({unit}) id={res.get('orderId')}")


def live_step(symbol: str, cfg: Config, env: str = "demo") -> None:
    if os.environ.get("TRADING_ENABLED", "1") == "0":
        print("Kill switch active (TRADING_ENABLED=0). Doing nothing.")
        return
    print(f"Mode: {'REAL MONEY' if env == 'live' else 'demo'} | {symbol}")
    max_order = dec(os.environ.get("MAX_ORDER_USD"), "0")
    if env == "live" and max_order <= 0:
        raise BybitError("Real-money mode requires MAX_ORDER_USD (e.g. 20) as a hard cap per buy.")

    closes = get_closes(symbol, max(cfg.slow * 2, 250))
    if len(closes) < cfg.slow + cfg.rsi_period:
        raise BybitError(f"Only {len(closes)} daily candles; need more history.")
    signal, last = signals(closes, cfg)[-1], closes[-1]
    print(f"Last daily close {last:,.2f} -> signal {'LONG' if signal else 'CASH'}")

    lot = get_lot_info(symbol)
    equity, usdt_free, base_free = get_balances(env, lot["base_coin"])
    held_value = base_free * dec(last)
    holding = held_value >= lot["min_amt"]
    print(f"Equity ${equity:,.2f} | free USDT {usdt_free:,.2f} | "
          f"{lot['base_coin']} {format(base_free, 'f')} (~${held_value:,.2f})")

    if signal == 1 and not holding:
        notional = min(equity * dec(cfg.max_position_pct), usdt_free)
        if max_order > 0:
            notional = min(notional, max_order)
        notional = notional.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if notional < lot["min_amt"]:
            print(f"Buy skipped: ${notional} is below the minimum order (${lot['min_amt']}).")
            return
        print(f"Buying ${notional} of {symbol}")
        place_market_order(env, symbol, "Buy", notional, "quoteCoin", "buy")
    elif signal == 0 and holding:
        qty = floor_to_step(base_free, lot["step"])
        if qty < lot["min_qty"] or qty <= 0:
            print("Sell skipped: quantity below exchange minimum.")
            return
        print(f"Selling {format(qty, 'f')} {lot['base_coin']}")
        place_market_order(env, symbol, "Sell", qty, "baseCoin", "sell")
    else:
        print("No action needed.")


def fund_demo() -> None:
    body = {"adjustType": 0, "utaDemoApplyMoney": [{"coin": "USDT", "amountStr": "10000"}]}
    private_request("demo", "POST", "/v5/account/demo-apply-money", body=body)
    print("Requested 10,000 demo USDT (limit: once per minute).")


# ----------------------------------------------------------------------------
def main() -> None:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backtest")
    b.add_argument("--symbol", default="BTCUSDT")
    b.add_argument("--years", type=int, default=3)
    b.add_argument("--synthetic", action="store_true")
    l = sub.add_parser("live")
    l.add_argument("--symbol", default="BTCUSDT")
    l.add_argument("--env", choices=["demo", "live"], default="demo")
    sub.add_parser("fund-demo")
    a = p.parse_args()
    cfg = Config()
    try:
        if a.cmd == "backtest":
            days = a.years * 365
            closes = synthetic_closes() if a.synthetic else get_closes(a.symbol, days)
            print_report("SYNTHETIC" if a.synthetic else a.symbol,
                         backtest(closes, cfg), len(closes))
        elif a.cmd == "fund-demo":
            fund_demo()
        else:
            live_step(a.symbol, cfg, a.env)
    except BybitError as e:
        raise SystemExit(f"ERROR: {e}")


if __name__ == "__main__":
    main()
