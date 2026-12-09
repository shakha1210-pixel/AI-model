"""Tenant-scoped provider request and token usage accounting.

Only provider-reported token counts are stored. Missing usage is represented as
unknown; this module never estimates tokens from prompt or response text.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Protocol

from workspace.adapters.base import Usage

if TYPE_CHECKING:
    from workspace.routing.fallback import FallbackCandidate

USAGE_TTL_SECONDS = 45 * 24 * 60 * 60


@dataclass(frozen=True)
class UsageTotals:
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    requests_with_usage: int = 0
    last_updated: float = 0.0

    def public_dict(self) -> dict[str, int | float | None]:
        return {
            "requests": self.requests,
            "input_tokens": self.input_tokens if self.requests_with_usage else None,
            "output_tokens": self.output_tokens if self.requests_with_usage else None,
            "total_tokens": self.total_tokens if self.requests_with_usage else None,
            "requests_with_usage": self.requests_with_usage,
            "last_updated": self.last_updated or None,
        }


class UsageStore(Protocol):
    async def record(
        self, user_id: str, candidate: FallbackCandidate, usage: Usage | None,
    ) -> None: ...

    async def get(
        self, user_id: str, candidate: FallbackCandidate, *, day: str | None = None,
    ) -> UsageTotals: ...


def _day_key(day: str | None = None) -> str:
    if day is not None:
        # Accept only an ISO calendar date to keep key construction predictable.
        datetime.strptime(day, "%Y-%m-%d")
        return day
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _key(user_id: str, candidate: FallbackCandidate, day: str) -> str:
    tenant = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    connection = hashlib.sha256(candidate.connection_id.encode("utf-8")).hexdigest()
    model = hashlib.sha256(candidate.model_id.encode("utf-8")).hexdigest()
    return f"apeiron:provider-usage:v1:{tenant}:{connection}:{model}:{day}"


def _reported_total(usage: Usage) -> int | None:
    if usage.total_tokens is not None:
        return usage.total_tokens
    if usage.input_tokens is not None and usage.output_tokens is not None:
        return usage.input_tokens + usage.output_tokens
    return None


class MemoryUsageStore:
    """Development/test-only daily counters; not shared between workers."""

    def __init__(self) -> None:
        self._data: dict[str, list[float]] = {}
        self._lock = asyncio.Lock()

    async def record(
        self, user_id: str, candidate: FallbackCandidate, usage: Usage | None,
    ) -> None:
        key = _key(user_id, candidate, _day_key())
        async with self._lock:
            values = self._data.setdefault(key, [0, 0, 0, 0, 0, 0.0])
            values[0] += 1
            if usage is not None:
                values[4] += 1
                if usage.input_tokens is not None:
                    values[1] += max(0, usage.input_tokens)
                if usage.output_tokens is not None:
                    values[2] += max(0, usage.output_tokens)
                total = _reported_total(usage)
                if total is not None:
                    values[3] += max(0, total)
            values[5] = time.time()

    async def get(
        self, user_id: str, candidate: FallbackCandidate, *, day: str | None = None,
    ) -> UsageTotals:
        async with self._lock:
            values = self._data.get(_key(user_id, candidate, _day_key(day)), [0, 0, 0, 0, 0, 0.0])
            return UsageTotals(
                requests=int(values[0]), input_tokens=int(values[1]),
                output_tokens=int(values[2]), total_tokens=int(values[3]),
                requests_with_usage=int(values[4]), last_updated=values[5],
            )


class RedisUsageStore:
    """Redis-backed daily counters shared by all API workers."""

    def __init__(self, redis_url: str) -> None:
        from redis.asyncio import Redis
        self._client = Redis.from_url(
            redis_url, decode_responses=True,
            socket_connect_timeout=2, socket_timeout=2,
        )

    async def record(
        self, user_id: str, candidate: FallbackCandidate, usage: Usage | None,
    ) -> None:
        key = _key(user_id, candidate, _day_key())
        pipe = self._client.pipeline(transaction=True)
        pipe.hincrby(key, "requests", 1)
        if usage is not None:
            pipe.hincrby(key, "requests_with_usage", 1)
            if usage.input_tokens is not None:
                pipe.hincrby(key, "input_tokens", max(0, usage.input_tokens))
            if usage.output_tokens is not None:
                pipe.hincrby(key, "output_tokens", max(0, usage.output_tokens))
            total = _reported_total(usage)
            if total is not None:
                pipe.hincrby(key, "total_tokens", max(0, total))
        pipe.hset(key, "last_updated", repr(time.time()))
        pipe.expire(key, USAGE_TTL_SECONDS)
        await pipe.execute()

    async def get(
        self, user_id: str, candidate: FallbackCandidate, *, day: str | None = None,
    ) -> UsageTotals:
        values = await self._client.hgetall(_key(user_id, candidate, _day_key(day)))
        return UsageTotals(
            requests=int(values.get("requests", 0)),
            input_tokens=int(values.get("input_tokens", 0)),
            output_tokens=int(values.get("output_tokens", 0)),
            total_tokens=int(values.get("total_tokens", 0)),
            requests_with_usage=int(values.get("requests_with_usage", 0)),
            last_updated=float(values.get("last_updated", 0.0)),
        )


_store: UsageStore | None = None


def get_usage_store() -> UsageStore:
    global _store
    if _store is not None:
        return _store
    redis_url = os.getenv("REDIS_URL", "").strip()
    if redis_url:
        _store = RedisUsageStore(redis_url)
    elif os.getenv("APP_ENV", "development").strip().lower() == "production":
        raise RuntimeError("REDIS_URL is required for production provider usage accounting")
    else:
        _store = MemoryUsageStore()
    return _store


def reset_usage_store_for_tests() -> None:
    global _store
    _store = None
