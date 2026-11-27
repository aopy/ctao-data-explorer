import inspect
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from functools import lru_cache

import redis.asyncio as redis
from ctao_shared.logging_config import setup_logging
from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.middleware.sessions import SessionMiddleware

from auth_service.config import get_auth_settings
from auth_service.redis_client import get_redis_pool
from auth_service.routers.auth import auth_api_router
from auth_service.routers.download_gateway import router as download_gateway_router
from auth_service.routers.oidc import oidc_router
from auth_service.routers.token_relay import router as token_relay_router

AUTH_PREFIX = "/auth"


@lru_cache
def _settings():
    return get_auth_settings()


def _init_redis_for_app(app: FastAPI) -> redis.ConnectionPool | None:
    pool = get_redis_pool()
    app.state.redis = redis.Redis(connection_pool=pool, decode_responses=True)
    return pool


async def _safe_close(obj: object) -> None:
    close = (
        getattr(obj, "aclose", None)
        or getattr(obj, "close", None)
        or getattr(obj, "disconnect", None)
    )
    if not close:
        return
    with suppress(RuntimeError):
        res = close()
        if inspect.isawaitable(res):
            await res


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = _init_redis_for_app(app)
    try:
        yield
    finally:
        r = getattr(app.state, "redis", None)
        if r is not None:
            await _safe_close(r)
        if pool is not None:
            await _safe_close(pool)


setup_logging(
    level=_settings().LOG_LEVEL,
    include_access=_settings().LOG_INCLUDE_ACCESS,
    json=_settings().LOG_JSON,
)

docs_enabled = _settings().ENABLE_DOCS

app = FastAPI(
    title="CTAO Auth Service",
    description="Central authentication & session service for CTAO applications",
    lifespan=lifespan,
    docs_url="/auth/docs" if docs_enabled else None,
    redoc_url=None,
    openapi_url="/auth/openapi.json" if docs_enabled else None,
    swagger_ui_oauth2_redirect_url="/auth/docs/oauth2-redirect" if docs_enabled else None,
)

if _settings().METRICS_ENABLED:
    from fastapi import Response
    from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

    @app.get(_settings().METRICS_ROUTE, include_in_schema=False)
    def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/health/live", include_in_schema=False)
def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready", include_in_schema=False)
def ready() -> dict[str, str]:
    return {"status": "ok"}


origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(
    SessionMiddleware,
    secret_key=_settings().SESSION_SECRET_KEY_OIDC,
    session_cookie="ctao_oidc_state_session",
    https_only=_settings().COOKIE_SECURE,
    max_age=600,
)

# auth service endpoints live under /auth/*
app.include_router(oidc_router, prefix=AUTH_PREFIX)
app.include_router(auth_api_router, prefix=AUTH_PREFIX)
# relay

app.include_router(download_gateway_router)
app.include_router(token_relay_router, prefix=AUTH_PREFIX)
