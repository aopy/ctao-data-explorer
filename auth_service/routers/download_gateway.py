"""Session/browser and bearer/CLI entry points for the same download resource."""

import re
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from ctao_shared.download_identity import verify_download_token
from ctao_shared.security import require_xsrf
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from auth_service.config import get_auth_settings
from auth_service.redis_client import get_redis_client
from auth_service.routers.auth import get_current_session_user_data

router = APIRouter()
PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def origin(settings):
    value = settings.DOWNLOAD_PUBLIC_ORIGIN.rstrip("/")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(503, "Download gateway origin is not configured")
    return value


@router.get("/.well-known/oauth-protected-resource")
async def metadata(settings=Depends(get_auth_settings)):
    return JSONResponse(
        {
            "resource": origin(settings),
            "authorization_servers": [settings.OIDC_ISSUER],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["openid", "offline_access", "wlcg.groups"],
        },
        headers=PRIVATE,
    )


async def credential(request: Request, settings=Depends(get_auth_settings)):
    header = request.headers.get("Authorization")
    if header is not None:
        parts = header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            token = None
        else:
            token = parts[1]
    else:
        # CLI bearer authentication does not depend on the browser session store.
        redis = get_redis_client()
        user = await get_current_session_user_data(request, redis)
        token = user.get("iam_access_token") if user else None
        if token and request.method == "POST":
            require_xsrf(request)
    try:
        if not token:
            raise HTTPException(401)
        await run_in_threadpool(
            verify_download_token, token, settings.OIDC_ISSUER, settings.DOWNLOAD_OIDC_AUDIENCE
        )
    except HTTPException as exc:
        if exc.status_code != 401:
            raise
        raise HTTPException(
            401,
            "Sign in to download",
            headers={
                **PRIVATE,
                "WWW-Authenticate": f'Bearer resource_metadata="{origin(settings)}/.well-known/oauth-protected-resource"',
            },
        ) from None
    return token


def relay_url(target, operation, download_id=None, file_id=None):
    """Bind requests to the operator's service origin and fixed route templates."""
    try:
        if any(c.isspace() for c in target) or "\\" in target:
            raise ValueError()
        base = httpx.URL(target)
        if (
            base.scheme not in ("http", "https")
            or not base.host
            or base.userinfo
            or base.query
            or base.fragment
        ):
            raise ValueError()
        if operation == "create":
            path = "/v1/downloads"
        else:
            validate_ids(download_id, file_id if file_id is not None else "1")
            # Reconstruct segments from parsed values, never interpolate raw path input.
            identifier = UUID(hex=download_id).hex
            if operation == "manifest":
                path = f"/v1/downloads/{identifier}/manifest"
            elif operation == "file":
                path = f"/v1/downloads/{identifier}/files/{int(file_id)}"
            else:
                raise ValueError()
        return base.copy_with(path=path)
    except (ValueError, TypeError, httpx.InvalidURL):
        raise HTTPException(503, "Invalid download relay configuration") from None


async def relay(request, operation, token, settings, download_id=None, file_id=None):
    target = settings.token_relay_targets.get("download")
    if not target:
        raise HTTPException(503, "Download service not configured")
    # The shared relay target still serves /api/v1/signed-urls for browser downloads.
    # Snapshot requests use the dedicated /v1 API on that same service origin.
    destination = relay_url(target, operation, download_id, file_id)
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    # Cookies and caller-supplied forwarding headers never cross this boundary.
    for name in ("Range", "If-Range"):
        if name in request.headers:
            headers[name] = request.headers[name]
    try:
        async with httpx.AsyncClient(
            timeout=settings.TOKEN_RELAY_TIMEOUT_SECONDS, follow_redirects=False
        ) as client:
            response = await client.request(
                request.method,
                destination,
                params=request.query_params,
                headers=headers,
                content=await request.body() if request.method == "POST" else None,
            )
    except httpx.RequestError:
        raise HTTPException(
            503, "Download service unavailable", headers={**PRIVATE, "Retry-After": "5"}
        ) from None
    forwarded = {
        name: response.headers[name]
        for name in ("Location", "Content-Type", "Retry-After", "Content-Disposition")
        if name in response.headers
    }
    return Response(
        response.content, status_code=response.status_code, headers={**forwarded, **PRIVATE}
    )


@router.post("/auth/downloads")
async def create(request: Request, token=Depends(credential), settings=Depends(get_auth_settings)):
    return await relay(request, "create", token, settings)


@router.get("/auth/downloads/{download_id}/manifest")
async def manifest(
    request: Request,
    download_id: str,
    token=Depends(credential),
    settings=Depends(get_auth_settings),
):
    validate_ids(download_id)
    return await relay(request, "manifest", token, settings, download_id=download_id)


@router.get("/v1/downloads/{download_id}/files/{file_id}")
async def file(
    request: Request,
    download_id: str,
    file_id: str,
    token=Depends(credential),
    settings=Depends(get_auth_settings),
):
    validate_ids(download_id, file_id)
    return await relay(request, "file", token, settings, download_id=download_id, file_id=file_id)


def validate_ids(download_id, file_id="1"):
    if (
        not isinstance(download_id, str)
        or not isinstance(file_id, str)
        or not re.fullmatch(r"[a-f0-9]{32}", download_id)
        or not re.fullmatch(r"[1-9][0-9]{0,18}", file_id)
    ):
        raise HTTPException(404, "Download not found or unavailable")
