"""Two-step, short-lived collection token exchange; never grant a CLI storage rights."""

import asyncio
from functools import lru_cache

import httpx
from fastapi import HTTPException

from download_service.config import get_download_settings
from download_service.token_exchange import ACCESS_TOKEN_TYPE, TOKEN_EXCHANGE_GRANT


def configured_exchange():
    """Read the destination independently of request data and bind it to IAM."""
    settings = get_download_settings()
    try:
        values = (settings.IAM_TOKEN_ENDPOINT, settings.DOWNLOAD_OIDC_ISSUER)
        if any(any(c.isspace() for c in value) or "\\" in value for value in values):
            raise ValueError()
        endpoint, issuer = (httpx.URL(value) for value in values)
        for url in (endpoint, issuer):
            if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
                raise ValueError()
        if (endpoint.host, endpoint.port) != (issuer.host, issuer.port):
            raise ValueError()
        return endpoint, (
            settings.DOWNLOAD_SERVICE_CLIENT_ID,
            settings.DOWNLOAD_SERVICE_CLIENT_SECRET,
        )
    except (ValueError, TypeError, httpx.InvalidURL):
        raise HTTPException(503, "Invalid download token exchange configuration") from None


async def _exchange(client, subject, scope, audience, lifetime):
    endpoint, auth = configured_exchange()
    try:
        response = await client.post(
            endpoint,
            auth=auth,
            data={
                "grant_type": TOKEN_EXCHANGE_GRANT,
                "subject_token": subject,
                "subject_token_type": ACCESS_TOKEN_TYPE,
                "requested_token_type": ACCESS_TOKEN_TYPE,
                "scope": scope,
                "audience": audience,
                "expires_in": str(lifetime),
            },
        )
        if response.status_code in (400, 401, 403):
            raise HTTPException(404, "Download not found or unavailable")
        if response.status_code != 200:
            raise HTTPException(503, "Identity service unavailable", headers={"Retry-After": "5"})
        data = response.json()
        if not isinstance(data.get("access_token"), str) or not data["access_token"]:
            raise ValueError()
        if set(data.get("scope", "").split()) != set(scope.split()):
            raise HTTPException(404, "Download not found or unavailable")
        ttl = int(data["expires_in"])
        if ttl <= 30 or ttl > lifetime:
            raise ValueError()
        if data.get("token_type", "").lower() != "bearer":
            raise ValueError()
        return data["access_token"], ttl
    except (httpx.RequestError, ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(
            503, "Invalid or unavailable identity response", headers={"Retry-After": "5"}
        ) from None


@lru_cache
def exchange_limit(limit):
    return asyncio.Semaphore(limit)


async def collection_token(settings, subject, collection):
    async with exchange_limit(settings.DOWNLOAD_TOKEN_EXCHANGE_CONCURRENCY):
        return await _collection_token(settings, subject, collection)


async def _collection_token(settings, subject, collection):
    if not settings.DOWNLOAD_STORAGE_AUDIENCE:
        raise HTTPException(503, "Invalid download token exchange configuration")
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        delegated, _ = await _exchange(
            client,
            subject,
            "openid wlcg.groups",
            settings.DOWNLOAD_SERVICE_CLIENT_ID,
            settings.DOWNLOAD_STORAGE_TOKEN_SECONDS,
        )
        return await _exchange(
            client,
            delegated,
            collection["scope"],
            settings.DOWNLOAD_STORAGE_AUDIENCE,
            settings.DOWNLOAD_STORAGE_TOKEN_SECONDS,
        )
