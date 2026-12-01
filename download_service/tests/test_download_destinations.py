"""Reject untrusted destination components before sending credentials."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from auth_service.routers.download_gateway import relay_url
from fastapi import HTTPException

from download_service import collection_tokens


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize(
    "identifier",
    ["../secret", "//evil.test", "a" * 32 + "?x=1", "%2e%2e", "a/b", "https://evil.test"],
)
def test_relay_rejects_path_injection(identifier):
    with pytest.raises(HTTPException):
        relay_url("http://download:8002/api/v1", "manifest", identifier)


@pytest.mark.parametrize("number", ["../1", "1?x=1", "1/secret", "0", "01", "1#x", "1" * 100])
def test_relay_rejects_invalid_file_segments(number):
    with pytest.raises(HTTPException):
        relay_url("http://download:8002/api/v1", "file", "a" * 32, number)


@pytest.mark.parametrize(
    "target",
    [
        "file:///tmp/data",
        "http://user:password@download",
        "http://download?target=evil",
        "http://download#fragment",
        "http://download\\@evil",
        "http://download\n",
    ],
)
def test_relay_rejects_invalid_operator_url(target):
    with pytest.raises(HTTPException) as caught:
        relay_url(target, "create")
    assert caught.value.status_code == 503


def test_relay_keeps_service_origin_and_fixed_path():
    result = relay_url("http://download:8002/api/v1", "file", "a" * 32, "17")
    assert str(result) == "http://download:8002/v1/downloads/" + "a" * 32 + "/files/17"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "endpoint",
    [
        "https://evil.test/token",
        "http://iam.test/token",
        "https://iam.test:444/token",
        "https://user:secret@iam.test/token",
        "https://iam.test/token?url=evil",
        "https://iam.test/token#fragment",
        "https://iam.test\\@evil/token",
        "https://iam.test/token\n",
    ],
)
async def test_exchange_rejects_destination_before_post(monkeypatch, endpoint):
    settings = SimpleNamespace(
        IAM_TOKEN_ENDPOINT=endpoint,
        DOWNLOAD_OIDC_ISSUER="https://iam.test/",
        DOWNLOAD_SERVICE_CLIENT_ID="client",
        DOWNLOAD_SERVICE_CLIENT_SECRET="secret",
    )
    monkeypatch.setattr(collection_tokens, "get_download_settings", lambda: settings)
    client = SimpleNamespace(post=AsyncMock())
    with pytest.raises(HTTPException) as caught:
        await collection_tokens._exchange(client, "user-token", "openid", "aud", 300)
    assert caught.value.status_code == 503
    client.post.assert_not_awaited()


@pytest.mark.anyio
async def test_exchange_does_not_follow_redirect(monkeypatch):
    settings = SimpleNamespace(
        IAM_TOKEN_ENDPOINT="https://iam.test/token",
        DOWNLOAD_OIDC_ISSUER="https://iam.test/",
        DOWNLOAD_SERVICE_CLIENT_ID="client",
        DOWNLOAD_SERVICE_CLIENT_SECRET="secret",
        DOWNLOAD_STORAGE_AUDIENCE="storage",
        DOWNLOAD_STORAGE_TOKEN_SECONDS=300,
    )
    monkeypatch.setattr(collection_tokens, "get_download_settings", lambda: settings)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(307, headers={"Location": "https://evil.test/token"})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        collection_tokens.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs),
    )
    with pytest.raises(HTTPException) as caught:
        await collection_tokens._collection_token(
            settings, "user-token", {"scope": "storage.read:/data/"}
        )
    assert caught.value.status_code == 503
    assert len(requests) == 1
    assert str(requests[0].url) == "https://iam.test/token"
