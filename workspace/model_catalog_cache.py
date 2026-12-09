"""Tenant-scoped model catalog cache with stale-on-provider-error fallback.

Catalog keys deliberately exclude API credentials. Cache values contain only
public model metadata and synchronization timestamps.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol

from workspace.model_catalog import (
    ModelCatalogError,
    ModelCatalogUnsupported,
    ModelInfo,
    list_provider_models,
)

FRESH_TTL_SECONDS = 15 * 60
STALE_TTL_SECONDS = 7 * 24 * 60 * 60


@dataclass(frozen=True)
class CatalogRecord:
    models: tuple[ModelInfo, ...]
    last_synced_at: float
    fresh_until: float

    def encode(self) -> str:
        return json.dumps({
            "models": [item.public_dict() for item in self.models],
            "last_synced_at": self.last_synced_at,
            "fresh_until": self.fresh_until,
        }, separators=(",", ":"))

    @classmethod
    def decode(cls, raw: str) -> "CatalogRecord":
        data = json.loads(raw)
        models = data.get("models")
        if not isinstance(models, list):
            raise ValueError("Invalid cached model catalog")
        normalized = tuple(
            ModelInfo(
                id=item["id"],
                name=item.get("name") or item["id"],
                owned_by=item.get("owned_by"),
            )
            for item in models
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        )
        return cls(
            models=normalized,
            last_synced_at=float(data["last_synced_at"]),
            fresh_until=float(data["fresh_until"]),
        )


class CatalogCacheStore(Protocol):
    async def get(self, key: str) -> CatalogRecord | None: ...
    async def set(self, key: str, record: CatalogRecord) -> None: ...


def _cache_key(user_id: str, connection_id: str, provider_id: str, base_url: str | None) -> str:
    # Hash tenant and connection identifiers; never include API key or URL query data.
    tenant = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    connection = hashlib.sha256(connection_id.encode("utf-8")).hexdigest()
    endpoint = hashlib.sha256((base_url or "").encode("utf-8")).hexdigest()
    return f"apeiron:model-catalog:v1:{tenant}:{connection}:{provider_id}:{endpoint}"


class MemoryCatalogCache:
    """Development/test cache; process-local and not shared between workers."""

    def __init__(self) -> None:
        self._values: dict[str, tuple[CatalogRecord, float]] = {}
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> CatalogRecord | None:
        async with self._lock:
            entry = self._values.get(key)
            if entry is None:
                return None
            record, expires_at = entry
            if expires_at <= time.time():
                self._values.pop(key, None)
                return None
            return record

    async def set(self, key: str, record: CatalogRecord) -> None:
        async with self._lock:
            self._values[key] = (record, time.time() + STALE_TTL_SECONDS)


class RedisCatalogCache:
    """Redis cache shared across API workers; retains stale data for seven days."""

    def __init__(self, redis_url: str) -> None:
        from redis.asyncio import Redis
        self._client = Redis.from_url(
            redis_url, decode_responses=True,
            socket_connect_timeout=2, socket_timeout=2,
        )

    async def get(self, key: str) -> CatalogRecord | None:
        raw = await self._client.get(key)
        if raw is None:
            return None
        try:
            return CatalogRecord.decode(raw)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            await self._client.delete(key)
            return None

    async def set(self, key: str, record: CatalogRecord) -> None:
        await self._client.set(key, record.encode(), ex=STALE_TTL_SECONDS)


_store: CatalogCacheStore | None = None


def get_catalog_cache() -> CatalogCacheStore:
    global _store
    if _store is not None:
        return _store
    redis_url = os.getenv("REDIS_URL", "").strip()
    if redis_url:
        _store = RedisCatalogCache(redis_url)
    else:
        _store = MemoryCatalogCache()
    return _store


def reset_catalog_cache_for_tests() -> None:
    global _store
    _store = None


@dataclass(frozen=True)
class CatalogResult:
    models: tuple[ModelInfo, ...]
    cache_hit: bool
    stale: bool
    last_synced_at: str
    fresh_until: str
    warning: str | None = None


def _iso(timestamp: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


async def get_cached_provider_models(
    *,
    user_id: str,
    connection_id: str,
    provider_id: str,
    api_key: str,
    base_url: str | None = None,
    force_refresh: bool = False,
    fetcher: Callable[..., Awaitable[list[ModelInfo]]] = list_provider_models,
    store: CatalogCacheStore | None = None,
) -> CatalogResult:
    """Return a fresh catalog, or stale cached metadata when refresh fails."""
    cache = store or get_catalog_cache()
    key = _cache_key(user_id, connection_id, provider_id, base_url)
    now = time.time()
    try:
        cached = await cache.get(key)
    except Exception:
        # A cache outage must not prevent a live provider catalog request.
        cached = None

    if cached is not None and cached.fresh_until > now and not force_refresh:
        return CatalogResult(
            cached.models, True, False,
            _iso(cached.last_synced_at), _iso(cached.fresh_until),
        )

    try:
        models = await fetcher(provider_id, api_key=api_key, base_url=base_url)
    except ModelCatalogUnsupported:
        raise
    except ModelCatalogError as exc:
        if cached is None:
            raise
        return CatalogResult(
            cached.models, True, True,
            _iso(cached.last_synced_at), _iso(cached.fresh_until),
            warning=str(exc),
        )

    synced_at = time.time()
    record = CatalogRecord(
        models=tuple(models),
        last_synced_at=synced_at,
        fresh_until=synced_at + FRESH_TTL_SECONDS,
    )
    # Cache is best-effort: a Redis outage must not make provider discovery fail.
    try:
        await cache.set(key, record)
    except Exception:
        pass
    return CatalogResult(
        record.models, False, False,
        _iso(record.last_synced_at), _iso(record.fresh_until),
    )
