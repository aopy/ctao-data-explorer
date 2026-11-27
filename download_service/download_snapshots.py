"""Manifest downloads: authenticated immutable snapshots and short-lived dCache redirects."""

import json
import logging
import re
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree.ElementTree import Element, SubElement, tostring

import httpx
from ctao_shared.download_identity import verify_download_token
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from download_service.collection_tokens import collection_token
from download_service.config import get_download_settings
from download_service.download_store import get_download_store, key_for
from download_service.security import require_bearer_token

router = APIRouter(prefix="/v1/downloads", tags=["downloads"])
logger = logging.getLogger(__name__)
PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class CreateDownload(BaseModel):
    basket_id: int = Field(gt=0)


async def identity(token=Depends(require_bearer_token), settings=Depends(get_download_settings)):
    claims = await run_in_threadpool(
        verify_download_token, token, settings.DOWNLOAD_OIDC_ISSUER, settings.DOWNLOAD_OIDC_AUDIENCE
    )
    return claims, token


def owner(claims):
    return [claims["iss"], claims["sub"]]


def collections(settings):
    try:
        values = json.loads(settings.DOWNLOAD_COLLECTIONS_JSON)
        if not isinstance(values, dict) or not values:
            raise ValueError()
        for value in values.values():
            prefix = value["storage_prefix"]
            parsed = urlsplit(prefix)
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.query
                or parsed.fragment
                or parsed.username
                or not prefix.endswith("/")
                or not value["lfn_prefix"].startswith("lfn:/")
                or not value["lfn_prefix"].endswith("/")
                or value["scope"] != "storage.read:" + parsed.path
                or not isinstance(value.get("groups", []), list)
            ):
                raise ValueError()
        return values
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(503, "Invalid download collection configuration") from None


def resolve_file(row, settings):
    reference = row.get("lfn") or row.get("access_url") or ""
    for name, collection in sorted(
        collections(settings).items(),
        key=lambda item: (
            -len(item[1]["lfn_prefix" if reference.startswith("lfn:") else "storage_prefix"])
        ),
    ):
        prefix = (
            collection["lfn_prefix"]
            if reference.startswith("lfn:")
            else collection["storage_prefix"]
        )
        if not reference.startswith(prefix):
            continue
        suffix = reference[len(prefix) :]
        # Reject traversal, encoded separators, query credentials, and ambiguous paths.
        if (
            not suffix
            or any(part in ("", ".", "..") for part in suffix.split("/"))
            or not re.fullmatch(r"[A-Za-z0-9_./-]+", suffix)
        ):
            break
        return name, suffix
    raise HTTPException(404, "Download not found or unavailable")


def allowed(claims, collection):
    if collection.get("public") is True:
        return True
    groups = claims.get("wlcg.groups", claims.get("groups", []))
    return isinstance(groups, list) and bool(set(groups) & set(collection.get("groups", [])))


async def catalogue(settings, basket_id, token):
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
            result = await client.get(
                settings.DOWNLOAD_CATALOGUE_BASE_URL.rstrip("/")
                + f"/api/basket/groups/{basket_id}/download-catalogue",
                headers={"Authorization": "Bearer " + token},
            )
        if result.status_code in (401, 403, 404):
            raise HTTPException(404, "Download not found or unavailable")
        result.raise_for_status()
        return result.json()["files"]
    except (httpx.HTTPError, ValueError, KeyError):
        raise HTTPException(503, "Catalogue unavailable") from None


@router.post("")
async def create(
    payload: CreateDownload,
    user=Depends(identity),
    settings=Depends(get_download_settings),
    store=Depends(get_download_store),
):
    claims, token = user
    if not await store.allow(["create", *owner(claims)], settings.DOWNLOAD_CREATES_PER_MINUTE):
        raise HTTPException(
            429, "Download creation limit reached", headers={"Retry-After": "60", **PRIVATE}
        )
    # The server loads basket membership and re-queries TAP: browser metadata is not trusted.
    rows = await catalogue(settings, payload.basket_id, token)
    files, excluded, seen = [], [], set()
    config = collections(settings)
    for row in rows:
        try:
            collection, suffix = resolve_file(row, settings)
            if not allowed(claims, config[collection]):
                raise HTTPException(404)
            key = config[collection]["storage_prefix"] + suffix
            if key in seen:
                continue
            seen.add(key)
            files.append(
                {
                    "id": str(len(files) + 1),
                    "collection": collection,
                    "suffix": suffix,
                    "collection_version": key_for(config[collection]),
                    "filename": suffix.rsplit("/", 1)[-1],
                    "size": row.get("size_bytes"),
                    "checksum": row.get("checksum"),
                }
            )
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            excluded.append({"obs_id": row.get("obs_id"), "reason": "unavailable"})
    if not files:
        raise HTTPException(404, "No downloadable files in basket")
    download_id = uuid.uuid4().hex
    await store.create(
        download_id,
        {"owner": owner(claims), "basket_id": payload.basket_id, "files": files},
        settings.DOWNLOAD_IDLE_SECONDS,
    )
    return JSONResponse(
        {
            "download_id": download_id,
            "basket_id": payload.basket_id,
            "file_count": len(files),
            "known_size_bytes": sum(f["size"] for f in files if f["size"] is not None),
            "unknown_size_count": sum(f["size"] is None for f in files),
            "excluded": excluded,
            "included": [
                {"file_id": f["id"], "filename": f["filename"], "size": f["size"]} for f in files
            ],
            "idle_expiry_seconds": settings.DOWNLOAD_IDLE_SECONDS,
        },
        headers=PRIVATE,
    )


async def snapshot(download_id, claims, store, settings):
    if not re.fullmatch("[a-f0-9]{32}", download_id):
        raise HTTPException(404, "Download not found or unavailable")
    value = await store.read(download_id)
    if not value or value["owner"] != owner(claims):
        raise HTTPException(404, "Download not found or unavailable")
    await store.touch(download_id, settings.DOWNLOAD_IDLE_SECONDS)
    return value


@router.get("/{download_id}/manifest")
async def manifest(
    download_id: str,
    format: str = Query("ndjson", pattern="^(ndjson|urls|metalink)$"),
    user=Depends(identity),
    settings=Depends(get_download_settings),
    store=Depends(get_download_store),
):
    value = await snapshot(download_id, user[0], store, settings)
    base = settings.DOWNLOAD_PUBLIC_ORIGIN.rstrip("/")
    parsed_base = urlsplit(base)
    if (
        parsed_base.scheme != "https"
        or not parsed_base.hostname
        or parsed_base.username
        or parsed_base.path
        or parsed_base.query
        or parsed_base.fragment
    ):
        raise HTTPException(503, "Public gateway origin is not configured")
    entries = [
        {
            "url": f"{base}/v1/downloads/{download_id}/files/{f['id']}",
            "filename": f["filename"],
            "size": f["size"],
            "checksum": f["checksum"],
        }
        for f in value["files"]
    ]
    if format == "urls":
        body, media = "\n".join(f["url"] for f in entries) + "\n", "text/plain"
    elif format == "metalink":
        root = Element("metalink", xmlns="urn:ietf:params:xml:ns:metalink")
        for entry in entries:
            element = SubElement(root, "file", name=entry["filename"])
            SubElement(element, "url").text = entry["url"]
            if entry["size"] is not None:
                SubElement(element, "size").text = str(entry["size"])
            if entry["checksum"]:
                SubElement(element, "hash", type=entry["checksum"]["algorithm"]).text = entry[
                    "checksum"
                ]["value"]
        body, media = tostring(root, encoding="unicode"), "application/metalink4+xml"
    else:
        body, media = (
            "\n".join(json.dumps(entry) for entry in entries) + "\n",
            "application/x-ndjson",
        )
    return Response(body, media_type=media, headers=PRIVATE)


@router.get("/{download_id}/files/{file_id}")
async def start(
    download_id: str,
    file_id: str,
    user=Depends(identity),
    settings=Depends(get_download_settings),
    store=Depends(get_download_store),
):
    claims, access_token = user
    value = await snapshot(download_id, claims, store, settings)
    entry = next((f for f in value["files"] if f["id"] == file_id), None)
    config = collections(settings)
    collection = config.get(entry["collection"]) if entry else None
    if (
        not collection
        or entry["collection_version"] != key_for(collection)
        or not allowed(claims, collection)
    ):
        raise HTTPException(404, "Download not found or unavailable")
    if not await store.allow(owner(claims), settings.DOWNLOAD_STARTS_PER_MINUTE):
        raise HTTPException(
            429, "File start limit reached", headers={"Retry-After": "60", **PRIVATE}
        )
    key = key_for(owner(claims), entry["collection"], collection)
    storage_token = await store.cached(key)
    if not storage_token:
        async with store.lock(key):
            storage_token = await store.cached(key)
            if not storage_token:
                storage_token, ttl = await collection_token(settings, access_token, collection)
                await store.cache(key, storage_token, ttl - 30)
    parsed = urlsplit(collection["storage_prefix"] + entry["suffix"])
    location = urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            urlencode([*parse_qsl(parsed.query), ("authz", storage_token)]),
            "",
        )
    )
    logger.info(
        "download_file_start download=%s file=%s owner=%s",
        download_id,
        file_id,
        key_for(owner(claims)),
    )
    return RedirectResponse(location, status_code=302, headers=PRIVATE)
