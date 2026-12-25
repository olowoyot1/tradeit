import asyncio
import hashlib
import hmac
import os
import time
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from fastapi import Header, HTTPException
from jwt import PyJWKClient


@lru_cache(maxsize=1)
def _jwks_client() -> PyJWKClient:
    url = os.getenv("NEON_AUTH_JWKS_URL", "").strip()
    base_url = os.getenv("NEON_AUTH_BASE_URL", "").strip().rstrip("/")
    if not url or not base_url:
        raise HTTPException(status_code=503, detail="Authentication is not configured.")
    parsed_url = urlsplit(url)
    parsed_base = urlsplit(base_url)
    if (
        parsed_url.scheme != "https"
        or parsed_base.scheme != "https"
        or not parsed_url.hostname
        or parsed_url.hostname != parsed_base.hostname
    ):
        raise HTTPException(status_code=503, detail="Authentication is not configured.")
    return PyJWKClient(url, timeout=5, cache_jwk_set=True, lifespan=3600)


def _verify_owner_token(token: str) -> dict:
    try:
        base_url = os.getenv("NEON_AUTH_BASE_URL", "").strip().rstrip("/")
        owner_email = os.getenv("OWNER_EMAIL", "").strip().lower()
        if not base_url or not owner_email:
            raise HTTPException(status_code=503, detail="Authentication is not configured.")
        signing_key = _jwks_client().get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            signing_key,
            algorithms=["RS256", "ES256", "EdDSA"],
            issuer=base_url,
            audience=base_url,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            leeway=30,
        )
    except HTTPException:
        raise
    except (jwt.PyJWTError, Exception) as exc:
        raise HTTPException(status_code=401, detail="Sign in with the authorized owner account.") from exc

    email = str(claims.get("email", "")).strip().lower()
    if email != owner_email or claims.get("emailVerified") is not True:
        raise HTTPException(status_code=403, detail="This account is not authorized to view balances.")
    return claims


def require_owner(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Sign in is required to view account balances.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _verify_owner_token(authorization[7:].strip())


def _decimal(value: object) -> Decimal:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else Decimal(0)
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(0)


def _as_number(value: Decimal) -> float:
    return float(value)


async def fetch_alpaca_account() -> dict:
    key = os.getenv("APCA_API_KEY_ID", "").strip()
    secret = os.getenv("APCA_API_SECRET_KEY", "").strip()
    if not key or not secret:
        return {"provider": "alpaca", "status": "not_configured"}

    mode = os.getenv("APCA_ACCOUNT_MODE", "paper").strip().lower()
    if mode not in {"paper", "live"}:
        return {"provider": "alpaca", "status": "configuration_error"}
    host = "paper-api.alpaca.markets" if mode == "paper" else "api.alpaca.markets"
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            response = await client.get(
                f"https://{host}/v2/account",
                headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
            )
        if response.status_code == 401:
            return {"provider": "alpaca", "status": "credentials_rejected"}
        response.raise_for_status()
        account = response.json()
        return {
            "provider": "alpaca",
            "status": "connected",
            "mode": mode,
            "currency": account.get("currency", "USD"),
            "cash": account.get("cash"),
            "equity": account.get("equity"),
            "portfolio_value": account.get("portfolio_value"),
            "buying_power": account.get("buying_power"),
        }
    except (httpx.HTTPError, ValueError, TypeError):
        return {"provider": "alpaca", "status": "unavailable"}


def _binance_signed_url(path: str, key: str, secret: str, base_url: str) -> tuple[str, dict]:
    params = {"recvWindow": 5000, "timestamp": int(time.time() * 1000)}
    query = urlencode(params)
    signature = hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()
    return f"{base_url}{path}?{query}&signature={signature}", {"X-MBX-APIKEY": key}


async def _binance_get(client: httpx.AsyncClient, path: str, key: str, secret: str, base_url: str):
    url, headers = _binance_signed_url(path, key, secret, base_url)
    response = await client.get(url, headers=headers)
    if response.status_code in {401, 403}:
        raise PermissionError
    response.raise_for_status()
    return response.json()


async def fetch_binance_account() -> dict:
    key = os.getenv("BINANCE_API_KEY", "").strip()
    secret = os.getenv("BINANCE_API_SECRET", "").strip()
    if not key or not secret:
        return {"provider": "binance", "status": "not_configured"}

    mode = os.getenv("BINANCE_ACCOUNT_MODE", "live").strip().lower()
    if mode == "live":
        spot_url = "https://api.binance.com"
        futures_url = "https://fapi.binance.com"
        futures_path = "/fapi/v3/balance"
    elif mode == "testnet":
        spot_url = "https://testnet.binance.vision"
        futures_url = "https://testnet.binancefuture.com"
        futures_path = "/fapi/v2/balance"
    else:
        return {"provider": "binance", "status": "configuration_error"}

    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            spot, futures = await asyncio.gather(
                _binance_get(client, "/api/v3/account", key, secret, spot_url),
                _binance_get(client, futures_path, key, secret, futures_url),
            )
        spot_assets = []
        for item in spot.get("balances", []):
            free, locked = _decimal(item.get("free")), _decimal(item.get("locked"))
            total = free + locked
            if total > 0:
                spot_assets.append({"asset": str(item.get("asset", ""))[:24], "free": _as_number(free), "locked": _as_number(locked), "total": _as_number(total)})
        futures_assets = []
        for item in futures:
            balance = _decimal(item.get("balance"))
            if balance > 0:
                futures_assets.append({"asset": str(item.get("asset", ""))[:24], "wallet_balance": _as_number(balance), "available_balance": _as_number(_decimal(item.get("availableBalance")))})
        return {
            "provider": "binance",
            "status": "connected",
            "mode": mode,
            "spot_assets": spot_assets[:100],
            "futures_assets": futures_assets[:100],
        }
    except PermissionError:
        return {"provider": "binance", "status": "credentials_rejected"}
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return {"provider": "binance", "status": "unavailable"}
