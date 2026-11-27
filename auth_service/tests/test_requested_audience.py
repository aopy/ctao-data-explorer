"""The expected portal audience must be requested for login and renewal."""

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from authlib.integrations.starlette_client import OAuth

from auth_service import oauth_client


@pytest.mark.anyio
@pytest.mark.parametrize("audience", ["https://localhost:8443", ""])
async def test_login_code_exchange_and_refresh_request_audience(monkeypatch, audience):
    settings = SimpleNamespace(
        OIDC_SERVER_METADATA_URL="https://iam.test/.well-known/openid-configuration",
        CTAO_CLIENT_ID="portal-client",
        CTAO_CLIENT_SECRET="test-secret",
        OIDC_SCOPES="openid profile email offline_access",
        DOWNLOAD_OIDC_AUDIENCE=audience,
    )
    registry = OAuth()
    monkeypatch.setattr(oauth_client, "oauth", registry)
    monkeypatch.setattr(oauth_client, "_registered", False)
    monkeypatch.setattr(oauth_client, "get_auth_settings", lambda: settings)
    remote = oauth_client.get_oauth().ctao

    async def metadata():
        return {
            "authorization_endpoint": "https://iam.test/authorize",
            "token_endpoint": "https://iam.test/token",
        }

    monkeypatch.setattr(remote, "load_server_metadata", metadata)
    authorization = await remote.create_authorization_url(
        "http://localhost:8001/auth/oidc/callback"
    )
    params = parse_qs(urlsplit(authorization["url"]).query)
    assert params.get("audience") == ([audience] if audience else None)
    bodies = []

    def handle(request):
        bodies.append(parse_qs(request.content.decode()))
        return httpx.Response(
            200, json={"access_token": "test-token", "token_type": "Bearer", "expires_in": 300}
        )

    original = remote._get_oauth_client

    def client(**kwargs):
        instance = original(**kwargs)
        instance._transport = httpx.MockTransport(handle)
        instance._mounts = {}  # Ensure ambient proxy mounts do not escape this fixture.
        return instance

    monkeypatch.setattr(remote, "_get_oauth_client", client)
    await remote.fetch_access_token(
        grant_type="authorization_code",
        code="test-code",
        redirect_uri="http://localhost:8001/auth/oidc/callback",
    )
    await remote.fetch_access_token(grant_type="refresh_token", refresh_token="test-refresh")
    assert [body["grant_type"][0] for body in bodies] == ["authorization_code", "refresh_token"]
    assert all(body.get("audience") == ([audience] if audience else None) for body in bodies)
