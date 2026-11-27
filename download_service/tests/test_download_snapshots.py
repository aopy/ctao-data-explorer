"""Authorization and token-boundary regressions for frozen downloads."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from ctao_shared import download_identity
from fastapi import FastAPI, HTTPException

from download_service import collection_tokens, download_snapshots
from download_service.config import DownloadSettings, get_download_settings
from download_service.download_store import get_download_store


@pytest.fixture
def anyio_backend():
    return "asyncio"


class MemoryStore:
    def __init__(self):
        self.snapshots, self.tokens, self.locks = {}, {}, {}
        self.starts = {}

    async def create(self, key, value, ttl):
        self.snapshots[key] = json.loads(json.dumps(value))

    async def read(self, key):
        return self.snapshots.get(key)

    async def touch(self, key, ttl):
        pass

    async def cached(self, key):
        return self.tokens.get(key)

    async def cache(self, key, token, ttl):
        self.tokens[key] = token

    def lock(self, key):
        return self.locks.setdefault(key, asyncio.Lock())

    async def allow(self, owner, limit):
        key = str(owner)
        self.starts[key] = self.starts.get(key, 0) + 1
        return self.starts[key] <= limit


@pytest.fixture
def setup(monkeypatch):
    settings = DownloadSettings(
        _env_file=None,
        IAM_TOKEN_ENDPOINT="https://iam.test/token",
        DOWNLOAD_OIDC_ISSUER="https://iam.test/",
        DOWNLOAD_SERVICE_CLIENT_ID="download-service",
        DOWNLOAD_SERVICE_CLIENT_SECRET="secret",
        DOWNLOAD_PUBLIC_ORIGIN="https://portal.test",
        DOWNLOAD_STORAGE_AUDIENCE="storage",
        DOWNLOAD_COLLECTIONS_JSON=json.dumps(
            {
                "open": {
                    "lfn_prefix": "lfn:/data/",
                    "storage_prefix": "https://storage.test/archive/",
                    "scope": "storage.read:/archive/",
                    "groups": ["/ctao/open"],
                }
            }
        ),
    )
    claims = {"iss": "https://iam.test/", "sub": "alice", "wlcg.groups": ["/ctao/open"]}
    rows = [
        {
            "obs_id": "1",
            "lfn": "lfn:/data/dl3.fits",
            "size_bytes": 123,
            "checksum": {"algorithm": "sha256", "value": "a" * 64},
        },
        {"obs_id": "2", "access_url": "https://storage.test/archive/dl3.fits"},
        {"obs_id": "3", "lfn": "lfn:/unknown/no.fits"},
    ]
    monkeypatch.setattr(download_snapshots, "catalogue", AsyncMock(side_effect=lambda *a: rows))
    exchange = AsyncMock(return_value=("STORAGE-SECRET", 300))
    monkeypatch.setattr(download_snapshots, "collection_token", exchange)
    store = MemoryStore()
    app = FastAPI()
    app.include_router(download_snapshots.router)
    app.dependency_overrides[download_snapshots.identity] = lambda: (claims, "GATEWAY-TOKEN")
    app.dependency_overrides[get_download_settings] = lambda: settings
    app.dependency_overrides[get_download_store] = lambda: store
    return app, settings, claims, rows, store, exchange


@pytest.mark.anyio
async def test_snapshot_dedup_manifest_and_cached_token(setup):
    app, _settings, claims, rows, _store, exchange = setup
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://portal.test"
    ) as client:
        created = await client.post("/v1/downloads", json={"basket_id": 7})
        assert created.status_code == 200
        value = created.json()
        assert value["file_count"] == 1
        assert len(value["excluded"]) == 1
        assert exchange.await_count == 0
        base = "/v1/downloads/" + value["download_id"]
        rows.clear()  # Later basket/catalogue changes cannot alter this snapshot.
        for format in ("ndjson", "metalink", "urls"):
            manifest = await client.get(base + "/manifest", params={"format": format})
            assert manifest.status_code == 200
            assert f"https://portal.test{base}/files/1" in manifest.text
            if format == "ndjson":
                row = json.loads(manifest.text)
                assert set(row) == {"url", "filename", "size", "checksum"}
            assert "storage.test" not in manifest.text
            assert "TOKEN" not in manifest.text
            assert manifest.headers["cache-control"] == "no-store"
        results = await asyncio.gather(*[client.get(base + "/files/1") for _ in range(10)])
        assert all(response.status_code == 302 for response in results)
        assert exchange.await_count == 1
        assert "authz=STORAGE-SECRET" in results[0].headers["location"]
        assert results[0].headers["referrer-policy"] == "no-referrer"
        assert (await client.get(base + "/files/99")).status_code == 404
        claims["sub"] = "mallory"
        assert (await client.get(base + "/manifest")).status_code == 404
        assert (await client.get(base + "/files/1")).status_code == 404
        assert exchange.await_count == 1


@pytest.mark.anyio
async def test_permissions_rate_limit_and_expiry(setup):
    app, settings, claims, _rows, store, _exchange = setup
    settings.DOWNLOAD_STARTS_PER_MINUTE = 1
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://portal.test"
    ) as client:
        value = (await client.post("/v1/downloads", json={"basket_id": 7})).json()
        base = "/v1/downloads/" + value["download_id"]
        assert (await client.get(base + "/files/1")).status_code == 302
        response = await client.get(base + "/files/1")
        assert response.status_code == 429
        assert response.headers["retry-after"] == "60"
        claims["wlcg.groups"] = []
        assert (await client.get(base + "/files/1")).status_code == 404
        store.snapshots.clear()
        assert (await client.get(base + "/manifest")).status_code == 404


@pytest.mark.anyio
async def test_two_step_exchange_and_scope_equality(setup, monkeypatch):
    settings = setup[1]
    monkeypatch.setattr(collection_tokens, "get_download_settings", lambda: settings)
    calls = []

    async def handler(request):
        from urllib.parse import parse_qs

        body = parse_qs(request.content.decode())
        calls.append(body)
        return httpx.Response(
            200,
            json={
                "access_token": "token-" + str(len(calls)),
                "expires_in": 300,
                "token_type": "Bearer",
                "scope": body["scope"][0],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        delegated, _ = await collection_tokens._exchange(
            client, "user", "openid wlcg.groups", "download-service", 300
        )
        await collection_tokens._exchange(
            client, delegated, "storage.read:/archive/", "storage", 300
        )
    assert calls[1]["subject_token"] == ["token-1"]
    assert calls[1]["audience"] == ["storage"]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200,
                json={
                    "access_token": "BROAD-TOKEN",
                    "expires_in": 300,
                    "token_type": "Bearer",
                    "scope": "storage.read:/",
                },
            )
        )
    ) as client:
        with pytest.raises(HTTPException) as error:
            await collection_tokens._exchange(
                client, "user", "storage.read:/archive/", "storage", 300
            )
        assert error.value.status_code == 404


def test_strict_jwt(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        download_identity,
        "_keys",
        lambda issuer: SimpleNamespace(
            get_signing_key_from_jwt=lambda token: SimpleNamespace(key=key.public_key())
        ),
    )
    claims = {
        "iss": "https://iam.test/",
        "sub": "alice",
        "aud": "https://portal.test",
        "iat": int(time.time()),
        "exp": int(time.time()) + 300,
    }
    encode = lambda value: jwt.encode(value, key, algorithm="RS256")
    assert (
        download_identity.verify_download_token(encode(claims), claims["iss"], claims["aud"])["sub"]
        == "alice"
    )
    for change in ({"aud": "other"}, {"iss": "https://evil.test/"}, {"exp": 1}):
        with pytest.raises(HTTPException) as error:
            download_identity.verify_download_token(
                encode({**claims, **change}), claims["iss"], claims["aud"]
            )
        assert error.value.status_code == 401


@pytest.mark.parametrize(
    "reference",
    [
        "lfn:/data/../private/file",
        "lfn:/data/%2e%2e/private/file",
        "https://storage.test/archive/file?authz=secret",
        "https://storage.test.evil/archive/file",
        "http://storage.test/archive/file",
    ],
)
def test_storage_resolution_rejects_unsafe_references(setup, reference):
    with pytest.raises(HTTPException):
        download_snapshots.resolve_file({"access_url": reference}, setup[1])


@pytest.mark.anyio
async def test_encrypted_cache_and_redis_snapshot_ttl():
    from cryptography.fernet import Fernet

    from download_service.download_store import DownloadStore

    store = DownloadStore("redis://localhost:6379/0", Fernet.generate_key().decode())
    values = {}

    async def put(key, value, **kwargs):
        values[key] = (value, kwargs)

    async def get(key):
        return values.get(key, (None,))[0]

    # Verify persisted representations and TTLs without depending on a Redis daemon.
    await store.redis.aclose()
    store.redis = SimpleNamespace(set=put, get=get, delete=AsyncMock())
    await store.cache("abc", "STORAGE-SECRET", 270)
    encoded, options = values["download:token:abc"]
    assert "STORAGE-SECRET" not in encoded
    assert options["ex"] == 270
    assert await store.cached("abc") == "STORAGE-SECRET"
    await store.create("id", {"owner": ["issuer", "alice"], "files": []}, 86400)
    assert values["download:snapshot:id"][1] == {"ex": 86400, "nx": True}
