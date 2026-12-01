"""Shared expiring snapshots, encrypted collection tokens and file-start counters."""

import hashlib
import json
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from redis.asyncio import Redis

from download_service.config import get_download_settings


def key_for(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


class DownloadStore:
    def __init__(self, url, encryption_key):
        self.redis = Redis.from_url(url, decode_responses=True)
        self.cipher = Fernet(encryption_key.encode())

    async def create(self, download_id, snapshot, ttl):
        await self.redis.set(
            "download:snapshot:" + download_id, json.dumps(snapshot), ex=ttl, nx=True
        )

    async def read(self, download_id):
        value = await self.redis.get("download:snapshot:" + download_id)
        return json.loads(value) if value else None

    async def touch(self, download_id, ttl):
        await self.redis.expire("download:snapshot:" + download_id, ttl)

    async def cached(self, key):
        value = await self.redis.get("download:token:" + key)
        if not value:
            return None
        try:
            return self.cipher.decrypt(value.encode()).decode()
        except InvalidToken:
            await self.redis.delete("download:token:" + key)
            return None

    async def cache(self, key, token, ttl):
        await self.redis.set(
            "download:token:" + key, self.cipher.encrypt(token.encode()).decode(), ex=ttl
        )

    def lock(self, key):
        return self.redis.lock("download:lock:" + key, timeout=60, blocking_timeout=35)

    async def allow(self, owner, limit):
        # Atomic fixed window; shared by every replica of the download service.
        script = "local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],60) end; return n"
        return await self.redis.eval(script, 1, "download:starts:" + key_for(owner)) <= limit


@lru_cache
def get_download_store():
    s = get_download_settings()
    if not s.DOWNLOAD_REDIS_URL or not s.DOWNLOAD_CACHE_ENCRYPTION_KEY:
        from fastapi import HTTPException

        raise HTTPException(503, "Download persistence is not configured")
    try:
        return DownloadStore(s.DOWNLOAD_REDIS_URL, s.DOWNLOAD_CACHE_ENCRYPTION_KEY)
    except ValueError:
        from fastapi import HTTPException

        raise HTTPException(503, "Invalid download persistence configuration") from None
