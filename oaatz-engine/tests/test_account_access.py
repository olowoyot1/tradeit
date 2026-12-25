import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

from app import account_access


@pytest.fixture
def signed_token(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    monkeypatch.setenv("NEON_AUTH_BASE_URL", "https://auth.example.test")
    monkeypatch.setenv("OWNER_EMAIL", "owner@example.test")

    class FakeJwksClient:
        def get_signing_key_from_jwt(self, token):
            return SimpleNamespace(key=public_key)

    monkeypatch.setattr(account_access, "_jwks_client", lambda: FakeJwksClient())

    def create_token(email="owner@example.test", verified=True):
        return jwt.encode(
            {
                "sub": "user-123",
                "email": email,
                "emailVerified": verified,
                "iss": "https://auth.example.test",
                "aud": "https://auth.example.test",
                "iat": int(time.time()),
                "exp": int(time.time()) + 3600,
            },
            private_key,
            algorithm="RS256",
        )

    return create_token


def test_verified_owner_can_be_authenticated(signed_token):
    claims = account_access._verify_owner_token(signed_token())
    assert claims["sub"] == "user-123"


@pytest.mark.parametrize(
    ("email", "verified"),
    [("someone-else@example.test", True), ("owner@example.test", False)],
)
def test_non_owner_or_unverified_user_is_denied(signed_token, email, verified):
    with pytest.raises(HTTPException) as error:
        account_access._verify_owner_token(signed_token(email, verified))
    assert error.value.status_code == 403


def test_token_from_another_issuer_is_denied(signed_token):
    token = signed_token()
    tampered = jwt.decode(token, options={"verify_signature": False})
    tampered["iss"] = "https://another-auth.example.test"
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(tampered, private_key, algorithm="RS256")
    with pytest.raises(HTTPException) as error:
        account_access._verify_owner_token(forged)
    assert error.value.status_code == 401


def test_binance_request_is_hmac_signed_without_exposing_secret():
    url, headers = account_access._binance_signed_url(
        "/api/v3/account", "public-key", "private-secret", "https://api.binance.com"
    )
    assert url.startswith("https://api.binance.com/api/v3/account?")
    assert "signature=" in url
    assert "private-secret" not in url
    assert headers == {"X-MBX-APIKEY": "public-key"}
