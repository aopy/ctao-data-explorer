"""Exercise the auth-service boundary without a live IAM or browser session."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from auth_service.config import get_auth_settings
from auth_service.routers import download_gateway as gateway
from fastapi import FastAPI, HTTPException


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def app(monkeypatch):
    settings = SimpleNamespace(
        DOWNLOAD_PUBLIC_ORIGIN="https://portal.test",
        OIDC_ISSUER="https://iam.test/",
        DOWNLOAD_OIDC_AUDIENCE="https://portal.test",
        token_relay_targets={"download": "http://download:8002/api/v1"},
        TOKEN_RELAY_TIMEOUT_SECONDS=30,
    )
    app = FastAPI()
    app.include_router(gateway.router)
    app.dependency_overrides[get_auth_settings] = lambda: settings
    monkeypatch.setattr(
        gateway,
        "verify_download_token",
        lambda token, *a: {"sub": "alice"} if token == "GOOD" else reject(),
    )
    monkeypatch.setattr(gateway, "get_redis_client", lambda: object())
    monkeypatch.setattr(gateway, "get_current_session_user_data", AsyncMock(return_value=None))
    return app


def reject():
    raise HTTPException(401)


@pytest.mark.anyio
async def test_discovery_and_challenge(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://portal.test"
    ) as client:
        metadata = await client.get("/.well-known/oauth-protected-resource")
        assert metadata.json()["resource"] == "https://portal.test"
        response = await client.get("/v1/downloads/" + "a" * 32 + "/files/1")
        assert response.status_code == 401
        assert (
            'resource_metadata="https://portal.test/.well-known/oauth-protected-resource"'
            in response.headers["www-authenticate"]
        )


@pytest.mark.anyio
async def test_bearer_never_falls_back_to_cookie(app, monkeypatch):
    user = AsyncMock(return_value={"iam_access_token": "GOOD"})
    monkeypatch.setattr(gateway, "get_current_session_user_data", user)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://portal.test"
    ) as client:
        response = await client.post(
            "/auth/downloads", headers={"Authorization": "Bearer BAD"}, json={"basket_id": 1}
        )
        assert response.status_code == 401
        user.assert_not_awaited()
        response = await client.post("/auth/downloads", json={"basket_id": 1})
        assert response.status_code == 403  # Session mutations need CSRF protection.


@pytest.mark.anyio
async def test_redirect_relay_no_cookie_or_storage_fetch(app, monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            302,
            headers={
                "Location": "https://storage.test/file?authz=STORAGE",
                "Set-Cookie": "secret=x",
            },
        )

    original = httpx.AsyncClient
    monkeypatch.setattr(
        gateway.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs),
    )
    async with original(
        transport=httpx.ASGITransport(app), base_url="https://portal.test"
    ) as client:
        response = await client.get(
            "/v1/downloads/" + "a" * 32 + "/files/1",
            headers={
                "Authorization": "Bearer GOOD",
                "Cookie": "ctao_session_main=PRIVATE",
                "Range": "bytes=10-",
            },
        )
    assert response.status_code == 302
    assert len(requests) == 1
    assert str(requests[0].url) == "http://download:8002/v1/downloads/" + "a" * 32 + "/files/1"
    assert requests[0].headers["Authorization"] == "Bearer GOOD"
    assert "Cookie" not in requests[0].headers
    assert requests[0].headers["Range"] == "bytes=10-"
    assert "set-cookie" not in response.headers
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "method,path,upstream",
    [
        ("POST", "/auth/downloads", "/v1/downloads"),
        (
            "GET",
            "/auth/downloads/" + "a" * 32 + "/manifest?format=ndjson",
            "/v1/downloads/" + "a" * 32 + "/manifest?format=ndjson",
        ),
    ],
)
async def test_manifest_gateway_relay_paths(app, monkeypatch, method, path, upstream):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        gateway.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs),
    )
    async with original(
        transport=httpx.ASGITransport(app), base_url="https://portal.test"
    ) as client:
        response = await client.request(
            method,
            path,
            headers={"Authorization": "Bearer GOOD"},
            **({"json": {"basket_id": 1}} if method == "POST" else {}),
        )
    assert response.status_code == 200
    assert str(seen[0].url) == "http://download:8002" + upstream


@pytest.mark.anyio
async def test_old_gateway_prefix_is_not_exposed(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://portal.test"
    ) as client:
        response = await client.get("/api/v1/downloads/" + "a" * 32 + "/files/1")
    assert response.status_code == 404
