"""Exercise resource-server authentication with real signed JWTs and no BFF session."""

import time
import uuid
from types import SimpleNamespace

import allure
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from api.auth import jwt_verifier


@pytest.fixture
def issue_token(monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    settings = SimpleNamespace(
        OIDC_ISSUER="https://iam.example.org/",
        OIDC_AUDIENCE="explorer",
        OIDC_CLOCK_SKEW_SECONDS=0,
    )
    monkeypatch.setattr(jwt_verifier, "get_api_settings", lambda: settings)
    verifier = jwt_verifier.JwtVerifier()
    monkeypatch.setattr(
        verifier,
        "_get_jwks_client",
        lambda: SimpleNamespace(
            get_signing_key_from_jwt=lambda token: SimpleNamespace(key=key.public_key())
        ),
    )
    monkeypatch.setattr(jwt_verifier, "get_verifier", lambda: verifier)

    def issue(sub="alice", *, overrides=None, omit=(), signing_key=None):
        claims = {
            "iss": settings.OIDC_ISSUER,
            "aud": "explorer",
            "sub": sub,
            "exp": int(time.time()) + 3600,
            "jti": uuid.uuid4().hex,
            "email": "same@example.org",
        }
        claims.update(overrides or {})
        for name in omit:
            claims.pop(name, None)
        return jwt.encode(claims, signing_key or key, algorithm="ES256")

    return issue


@pytest.mark.parametrize("path", ["/api/basket/groups", "/api/query-history"])
@pytest.mark.parametrize("authorization", [None, "Basic abc", "Bearer", "Bearer invalid"])
async def test_protected_reads_reject_missing_or_malformed_bearer(
    client, issue_token, path, authorization
):
    with allure.step("Session cookies cannot replace bearer authentication"):
        client.cookies.set("ctao_session_main", "opaque-session")
        client.cookies.set("__Host-ctao_session", "opaque-bff-session")
        headers = {} if authorization is None else {"Authorization": authorization}
        response = await client.get(path, headers=headers)
        assert response.status_code == 401


@pytest.mark.parametrize(
    "case",
    [
        "expired",
        "no_expiry",
        "invalid_expiry",
        "wrong_issuer",
        "wrong_audience",
        "no_subject",
        "empty_subject",
        "wrong_signature",
    ],
)
async def test_protected_read_rejects_invalid_signed_token(client, issue_token, case):
    with allure.step(f"Reject JWT with {case}"):
        overrides = {
            "expired": {"exp": int(time.time()) - 120},
            "invalid_expiry": {"exp": []},
            "wrong_issuer": {"iss": "https://other.example.org/"},
            "wrong_audience": {"aud": "other-service"},
            "empty_subject": {"sub": ""},
        }.get(case)
        token = issue_token(
            overrides=overrides,
            omit={"no_expiry": ("exp",), "no_subject": ("sub",)}.get(case, ()),
            signing_key=ec.generate_private_key(ec.SECP256R1())
            if case == "wrong_signature"
            else None,
        )
        response = await client.get(
            "/api/query-history", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 401


async def test_subject_owns_baskets_and_history_across_sessions(client, issue_token):
    alice = "alice-" + uuid.uuid4().hex
    bob = "bob-" + uuid.uuid4().hex
    client.cookies.set("XSRF-TOKEN", "csrf-token")

    def headers(sub):
        return {"Authorization": f"Bearer {issue_token(sub)}", "X-XSRF-TOKEN": "csrf-token"}

    with allure.step("Create a basket and history using a verified subject"):
        basket = await client.post(
            "/api/basket/groups", headers=headers(alice), json={"name": "Private basket"}
        )
        history = await client.post(
            "/api/query-history",
            headers=headers(alice),
            json={"query_params": {"q": "private"}, "results": {"rows": []}},
        )
        assert basket.status_code == history.status_code == 200
        basket_id, history_id = basket.json()["id"], history.json()["id"]

    with allure.step("Another subject with the same email cannot read or mutate those records"):
        assert (
            await client.get(f"/api/basket/groups/{basket_id}", headers=headers(bob))
        ).status_code == 404
        assert (
            await client.put(
                f"/api/basket/groups/{basket_id}", headers=headers(bob), json={"name": "Stolen"}
            )
        ).status_code == 404
        assert (
            await client.delete(f"/api/basket/groups/{basket_id}", headers=headers(bob))
        ).status_code == 404
        assert (await client.get("/api/query-history", headers=headers(bob))).json() == []
        assert (
            await client.delete(f"/api/query-history/{history_id}", headers=headers(bob))
        ).status_code == 404

    with allure.step("A replacement bearer token retains access without a session cookie"):
        client.cookies.clear()
        assert issue_token(alice) != issue_token(alice)
        groups = await client.get("/api/basket/groups", headers=headers(alice))
        histories = await client.get("/api/query-history", headers=headers(alice))
        assert groups.status_code == histories.status_code == 200
        assert basket_id in [group["id"] for group in groups.json()]
        assert history_id in [item["id"] for item in histories.json()]

    with allure.step("Mutations still require the existing CSRF pair"):
        response = await client.delete(f"/api/query-history/{history_id}", headers=headers(alice))
        assert response.status_code == 403
