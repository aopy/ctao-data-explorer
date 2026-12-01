"""Strict JWT authentication shared by the download gateway and download service."""

from functools import lru_cache
from urllib.parse import urlsplit

import httpx
import jwt
from fastapi import HTTPException
from jwt import PyJWKClient


@lru_cache(maxsize=16)
def _keys(issuer: str):
    # Discovery is bound to operator configuration, never a URL from a token.
    try:
        response = httpx.get(
            issuer.rstrip("/") + "/.well-known/openid-configuration",
            timeout=10,
            follow_redirects=False,
        )
        response.raise_for_status()
        metadata = response.json()
        uri = metadata["jwks_uri"]
        parsed = urlsplit(uri)
        if (
            metadata["issuer"] != issuer
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.fragment
        ):
            raise ValueError()
        return PyJWKClient(uri, cache_keys=False, lifespan=300, timeout=10)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "Identity verification temporarily unavailable") from None


def verify_download_token(token: str, issuer: str, audience: str) -> dict:
    if not issuer.startswith("https://") or not audience:
        raise HTTPException(503, "Download identity settings are not configured")
    try:
        claims = jwt.decode(
            token,
            _keys(issuer).get_signing_key_from_jwt(token).key,
            algorithms=["RS256", "RS512", "ES256"],
            issuer=issuer,
            audience=audience,
            options={"require": ["exp", "iat", "iss", "sub", "aud"]},
        )
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError()
        return claims
    except jwt.PyJWKClientConnectionError:
        raise HTTPException(503, "Identity verification temporarily unavailable") from None
    except (jwt.PyJWTError, ValueError):
        raise HTTPException(401, "Invalid access token") from None
