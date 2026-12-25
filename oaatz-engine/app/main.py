import asyncio
import math
import os
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import account_access, broker_markets, market_store, persistence
from app.lifecycle import (
    ClosePaperPositionRequest,
    OpenPaperPositionRequest,
    prepare_open,
)
from app.market_scanner import run_batch
from app.paper import PaperTradeRequest, simulate_round_trip
from app.signals import generate_research_signals

load_dotenv(".env.development.local", override=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    hyperliquid_base_url: str = "https://api.hyperliquid-testnet.xyz"
    min_daily_notional_volume_usd: float = 1_000_000
    max_abs_funding_rate: float = 0.001
    http_timeout_seconds: float = 10


def is_testnet_base_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == "https"
            and parsed.hostname == "api.hyperliquid-testnet.xyz"
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and parsed.path in ("", "/")
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False


settings = Settings()
if not is_testnet_base_url(settings.hyperliquid_base_url):
    raise RuntimeError(
        "This development service is restricted to the Hyperliquid testnet API host."
    )
app = FastAPI(title="OAATZ AI Trading Desk API", version="0.3.0")


@app.get("/", include_in_schema=False)
async def dashboard():
    return FileResponse(Path(__file__).with_name("dashboard.html"))


@app.get("/auth/config")
async def auth_config():
    base_url = os.getenv("NEON_AUTH_BASE_URL", "").strip().rstrip("/")
    if not base_url.startswith("https://"):
        raise HTTPException(status_code=503, detail="Authentication is not configured.")
    return {"base_url": base_url}


@app.get("/account-balances")
async def account_balances(
    response: Response,
    _owner: Annotated[dict, Depends(account_access.require_owner)],
):
    response.headers["Cache-Control"] = "private, no-store"
    alpaca, binance = await asyncio.gather(
        account_access.fetch_alpaca_account(),
        account_access.fetch_binance_account(),
    )
    return {"read_only": True, "accounts": [alpaca, binance]}


async def info(payload):
    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
        for attempt in range(4):
            try:
                response = await client.post(
                    settings.hyperliquid_base_url.rstrip("/") + "/info",
                    json=payload,
                )
                if response.status_code == 429 or response.status_code in {
                    500,
                    502,
                    503,
                    504,
                }:
                    if attempt == 3:
                        response.raise_for_status()
                    retry_after = response.headers.get("Retry-After")
                    delay = (
                        float(retry_after)
                        if retry_after and retry_after.isdigit()
                        else 2**attempt
                    )
                    await asyncio.sleep(min(delay, 10))
                    continue
                response.raise_for_status()
                return response.json()
            except httpx.RequestError:
                if attempt == 3:
                    raise
                await asyncio.sleep(2**attempt)
    raise RuntimeError("Hyperliquid request retries exhausted")


def number(value):
    try:
        parsed = float(value) if value is not None else None
        return parsed if parsed is not None and math.isfinite(parsed) else None
    except (TypeError, ValueError, OverflowError):
        return None


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "environment": "hyperliquid-testnet",
        "read_only": True,
        "live_execution_enabled": False,
    }


@app.get("/risk-policy")
async def risk_policy():
    return {
        "risk_per_trade_pct": 0.25,
        "max_leverage": 2.0,
        "daily_loss_stop_pct": 1.0,
        "withdrawals_allowed": False,
        "live_execution_enabled": False,
    }


@app.get("/markets")
async def markets(eligible_only: bool = False, dex: str = "native"):
    if dex == "all":
        raise HTTPException(
            status_code=503,
            detail="Full native + HIP-3 scans run in the persistent worker. Read /market-snapshot after configuring the database and worker.",
        )
    try:
        dex_name = "" if dex == "native" else dex
        payload = {"type": "metaAndAssetCtxs"}
        if dex_name:
            payload["dex"] = dex_name
        result = await info(payload)
        if not isinstance(result, list) or len(result) != 2:
            raise TypeError(f"Unexpected market-data structure for DEX {dex}")
        meta, contexts = result
        if (
            not isinstance(meta, dict)
            or not isinstance(meta.get("universe"), list)
            or not isinstance(contexts, list)
        ):
            raise TypeError(f"Unexpected market-data structure for DEX {dex}")
        universe = meta["universe"]
        if len(universe) != len(contexts):
            raise ValueError(f"Market/context count mismatch for DEX {dex}")
        rows = []
        for asset, ctx in zip(universe, contexts):
            if not isinstance(asset, dict) or not isinstance(ctx, dict):
                raise TypeError(f"Invalid market row for DEX {dex}")
            price = number(ctx.get("markPx")) or number(ctx.get("midPx"))
            volume = number(ctx.get("dayNtlVlm"))
            funding = number(ctx.get("funding"))
            reasons = []
            if not asset.get("name"):
                reasons.append("missing_market_symbol")
            if price is None or price <= 0:
                reasons.append("missing_or_invalid_price")
            if volume is None or volume < settings.min_daily_notional_volume_usd:
                reasons.append("daily_volume_below_threshold")
            if funding is None:
                reasons.append("funding_unavailable")
            elif abs(funding) > settings.max_abs_funding_rate:
                reasons.append("funding_outside_threshold")
            rows.append(
                {
                    "dex": dex_name or "native",
                    "coin": asset.get("name"),
                    "sz_decimals": asset.get("szDecimals"),
                    "max_leverage": asset.get("maxLeverage"),
                    "mark_price": number(ctx.get("markPx")),
                    "mid_price": number(ctx.get("midPx")),
                    "previous_day_price": number(ctx.get("prevDayPx")),
                    "daily_notional_volume_usd": volume,
                    "funding_rate": funding,
                    "open_interest": number(ctx.get("openInterest")),
                    "eligible_for_research": not reasons,
                    "eligibility_reasons": reasons,
                }
            )
        if eligible_only:
            rows = [row for row in rows if row["eligible_for_research"]]
        return {
            "environment": "hyperliquid-testnet",
            "read_only": True,
            "live_execution_enabled": False,
            "dex_count": 1,
            "market_count": len(rows),
            "markets": rows,
        }
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Hyperliquid testnet market-data request failed: " + str(exc),
        ) from exc


@app.get("/brokers")
async def brokers():
    return {
        "brokers": [
            {
                "id": broker_id,
                **details,
                "configured": (
                    all(broker_markets.get_alpaca_credentials())
                    if broker_id == "alpaca"
                    else True
                ),
                "market_data_only": True,
            }
            for broker_id, details in broker_markets.BROKERS.items()
        ],
        "paper_only": True,
        "auto_trade_enabled": False,
        "live_execution_enabled": False,
    }


@app.get("/broker-markets")
async def broker_market_data(
    broker: str = "hyperliquid",
    symbols: str | None = None,
):
    if broker not in broker_markets.BROKERS:
        raise HTTPException(
            status_code=422,
            detail="broker must be hyperliquid, binance, bybit, or alpaca",
        )
    try:
        if broker == "hyperliquid":
            result = await markets(dex="native")
            rows = result["markets"]
            for row in rows:
                row["dex"] = "hyperliquid"
        else:
            rows = await broker_markets.fetch_markets(broker, symbols=symbols)
        return {
            "broker": broker,
            "environment": broker_markets.BROKERS[broker]["environment"],
            "market_count": len(rows),
            "markets": rows,
            "market_data_only": True,
            "paper_only": True,
            "auto_trade_enabled": False,
            "live_execution_enabled": False,
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except broker_markets.BrokerMarketDataError as exc:
        if broker == "alpaca" and str(exc) == "Alpaca market data is not configured":
            raise HTTPException(
                status_code=503,
                detail="Alpaca market data requires APCA_API_KEY_ID and APCA_API_SECRET_KEY",
            ) from exc
        raise HTTPException(
            status_code=502, detail=f"{broker.capitalize()} market-data request failed"
        ) from exc


@app.get("/market-snapshot")
async def market_snapshot():
    try:
        return market_store.latest_snapshot()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail="Cached market snapshot read failed"
        ) from exc


@app.get("/research/signals")
async def research_signals(limit: int = 50):
    if limit < 1 or limit > 200:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
    try:
        snapshot = market_store.latest_snapshot()
        signals = generate_research_signals(snapshot.get("markets", []), limit=limit)
        return {
            "generated_by": "transparent_rule_engine_v1",
            "signal_count": len(signals),
            "signals": signals,
            "research_only": True,
            "auto_trade_enabled": False,
            "live_execution_enabled": False,
        }
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail="Research signal generation failed"
        ) from exc


@app.post("/paper/simulate")
async def paper_simulate(request: PaperTradeRequest):
    try:
        return simulate_round_trip(request)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/paper/positions")
async def paper_open(request: OpenPaperPositionRequest):
    try:
        data = prepare_open(request)
        result = persistence.open_position(data)
        return {
            **result,
            "mode": "paper",
            "live_execution_enabled": False,
            "orders_placed": 0,
        }
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        if "DATABASE_URL" in str(exc):
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        raise HTTPException(
            status_code=500, detail="Paper ledger operation failed"
        ) from exc


@app.get("/paper/strategy/status")
async def paper_strategy_status():
    from app.paper_strategy import (
        MAX_ADVERSE_ENTRY_DRIFT_PCT,
        MAX_HOLD,
        MAX_OPEN_POSITIONS,
        MIN_CONFIDENCE,
        STOP_DISTANCE_PCT,
        TARGET_DISTANCE_PCT,
        configured_equity,
        strategy_enabled,
    )

    try:
        enabled = strategy_enabled()
        last_run = persistence.latest_paper_strategy_run() if enabled else None
        return {
            "enabled": enabled,
            "status": "enabled" if enabled else "disabled",
            "market_source": "Hyperliquid testnet full-universe scanner",
            "equity_usd": configured_equity(),
            "strategy_id": "momentum-paper-v1",
            "rules": {
                "minimum_confidence": MIN_CONFIDENCE,
                "maximum_adverse_entry_drift_pct": MAX_ADVERSE_ENTRY_DRIFT_PCT,
                "stop_distance_pct": STOP_DISTANCE_PCT,
                "target_distance_pct": TARGET_DISTANCE_PCT,
                "maximum_open_positions": MAX_OPEN_POSITIONS,
                "maximum_hold_hours": MAX_HOLD.total_seconds() / 3600,
                "risk_per_trade_pct": 0.25,
                "maximum_leverage": 2.0,
                "daily_loss_stop_pct": 1.0,
                "cooldown_minutes": 30,
            },
            "last_run": last_run,
            "mode": "paper",
            "orders_placed": 0,
            "live_execution_enabled": False,
        }
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail="Paper strategy status unavailable"
        ) from exc


@app.get("/paper/positions")
async def paper_positions(status: str | None = None):
    if status not in (None, "open", "closed"):
        raise HTTPException(status_code=422, detail="status must be open or closed")
    try:
        return {
            "positions": persistence.list_positions(status),
            "live_execution_enabled": False,
        }
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Paper ledger read failed") from exc


@app.post("/paper/positions/{position_id}/close")
async def paper_close(position_id: str, request: ClosePaperPositionRequest):
    try:
        result = persistence.close_position(position_id, request.exit_price)
        return {
            **result,
            "mode": "paper",
            "live_execution_enabled": False,
            "orders_placed": 0,
        }
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail="Paper ledger operation failed"
        ) from exc


@app.get("/paper/positions/{position_id}/events")
async def paper_events(position_id: str):
    try:
        return {"events": persistence.list_events(position_id)}
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail="Paper event journal read failed"
        ) from exc


@app.get("/scanner/status")
async def scanner_status():
    try:
        return market_store.scanner_status()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail="Scanner status read failed"
        ) from exc


@app.get("/cron/market-scan")
async def cron_market_scan(authorization: str | None = Header(default=None)):
    import os

    secret = os.getenv("CRON_SECRET")
    if not secret:
        raise HTTPException(
            status_code=503,
            detail="CRON_SECRET must be configured before scheduled scans can run",
        )
    # Vercel Cron sends Authorization: Bearer <CRON_SECRET>.
    if authorization != f"Bearer {secret}":
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        return await run_batch()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail="Market scan batch failed") from exc


@app.get("/alpaca/desk/status")
async def alpaca_desk_status(
    response: Response,
    _owner: Annotated[dict, Depends(account_access.require_owner)],
):
    """Authenticated, read-only Alpaca account status for the desk."""
    from app.alpaca_trading import AlpacaLiveClient, AlpacaTradingError
    response.headers["Cache-Control"] = "private, no-store"
    client = None
    try:
        client = AlpacaLiveClient()
        return await client.status()
    except (AlpacaTradingError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Alpaca account status unavailable") from exc
    finally:
        if client is not None:
            await client.close()


@app.get("/alpaca/desk/opportunities")
async def alpaca_desk_opportunities(
    response: Response,
    _owner: Annotated[dict, Depends(account_access.require_owner)],
):
    from app.alpaca_opportunities import opportunities
    response.headers["Cache-Control"] = "private, no-store"
    try:
        rows = await opportunities()
        return {"broker": "alpaca", "mode": "watchlist_only",
                "feed": "iex", "opportunities": rows, "execution_enabled": False}
    except (broker_markets.BrokerMarketDataError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Alpaca stock data unavailable") from exc

@app.get("/alpaca/desk/strategy")
async def alpaca_strategy(
    response: Response,
    _owner: Annotated[dict, Depends(account_access.require_owner)],
):
    from app.alpaca_strategy_worker import run_strategy
    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await run_strategy()
    except (broker_markets.BrokerMarketDataError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Alpaca strategy data unavailable") from exc


@app.get("/cron/alpaca-strategy")
async def cron_alpaca_strategy(authorization: str | None = Header(default=None)):
    import hmac
    from app.alpaca_strategy_worker import run_strategy
    secret = os.getenv("CRON_SECRET")
    if not secret:
        raise HTTPException(status_code=503, detail="CRON_SECRET is required")
    if not hmac.compare_digest(authorization or "", f"Bearer {secret}"):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        return await run_strategy()
    except (broker_markets.BrokerMarketDataError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Alpaca strategy data unavailable") from exc
