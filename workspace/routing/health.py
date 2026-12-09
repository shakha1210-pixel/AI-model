"""Tenant-scoped provider health telemetry.

Stores aggregate success/failure counts and latency only. Never stores prompts,
responses, API keys, or upstream error bodies. Telemetry is best-effort.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from workspace.routing.fallback import FallbackCandidate

HEALTH_TTL_SECONDS = 30 * 24 * 60 * 60


@dataclass(frozen=True)
class ProviderHealth:
    successes: int
    failures: int
    total_latency_ms: float
    last_updated: float

    @property
    def attempts(self) -> int:
        return self.successes + self.failures

    @property
    def success_rate(self) -> float | None:
        return self.successes / self.attempts if self.attempts else None

    @property
    def average_latency_ms(self) -> float | None:
        return self.total_latency_ms / self.attempts if self.attempts else None

    def public_dict(self) -> dict[str, int | float | None]:
        return {
            "successes": self.successes,
            "failures": self.failures,
            "attempts": self.attempts,
            "success_rate": self.success_rate,
            "average_latency_ms": self.average_latency_ms,
            "last_updated": self.last_updated or None,
        }


class HealthStore(Protocol):
    async def record(
        self, user_id: str, candidate: FallbackCandidate, *,
        success: bool, latency_ms: float,
    ) -> None: ...

    async def get(
        self, user_id: str, candidate: FallbackCandidate,
    ) -> ProviderHealth: ...


def _key(user_id: str, candidate: FallbackCandidate) -> str:
    tenant = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    model = hashlib.sha256(candidate.model_id.encode("utf-8")).hexdigest()
    return f"apeiron:provider-health:v1:{tenant}:{candidate.connection_id}:{model}"


class MemoryHealthStore:
    """Development/test-only aggregate store; not shared between workers."""

    def __init__(self) -> None:
        self._data: dict[str, list[float]] = {}
        self._lock = asyncio.Lock()

    async def record(
        self, user_id: str, candidate: FallbackCandidate, *,
        success: bool, latency_ms: float,
    ) -> None:
        key = _key(user_id, candidate)
        async with self._lock:
            values = self._data.setdefault(key, [0.0, 0.0, 0.0, 0.0])
            values[0 if success else 1] += 1
            values[2] += max(0.0, float(latency_ms))
            values[3] = time.time()

    async def get(
        self, user_id: str, candidate: FallbackCandidate,
    ) -> ProviderHealth:
        async with self._lock:
            values = self._data.get(_key(user_id, candidate), [0.0, 0.0, 0.0, 0.0])
            return ProviderHealth(int(values[0]), int(values[1]), values[2], values[3])


class RedisHealthStore:
    """Redis aggregate store shared across workers."""

    def __init__(self, redis_url: str) -> None:
        from redis.asyncio import Redis
        self._client = Redis.from_url(
            redis_url, decode_responses=True,
            socket_connect_timeout=2, socket_timeout=2,
        )

    async def record(
        self, user_id: str, candidate: FallbackCandidate, *,
        success: bool, latency_ms: float,
    ) -> None:
        key = _key(user_id, candidate)
        pipe = self._client.pipeline(transaction=True)
        pipe.hincrby(key, "successes" if success else "failures", 1)
        pipe.hincrbyfloat(key, "total_latency_ms", max(0.0, float(latency_ms)))
        pipe.hset(key, "last_updated", repr(time.time()))
        pipe.expire(key, HEALTH_TTL_SECONDS)
        await pipe.execute()

    async def get(
        self, user_id: str, candidate: FallbackCandidate,
    ) -> ProviderHealth:
        values = await self._client.hgetall(_key(user_id, candidate))
        return ProviderHealth(
            successes=int(values.get("successes", 0)),
            failures=int(values.get("failures", 0)),
            total_latency_ms=float(values.get("total_latency_ms", 0.0)),
            last_updated=float(values.get("last_updated", 0.0)),
        )


_store: HealthStore | None = None


def get_health_store() -> HealthStore:
    global _store
    if _store is not None:
        return _store
    redis_url = os.getenv("REDIS_URL", "").strip()
    if redis_url:
        _store = RedisHealthStore(redis_url)
    else:
        _store = MemoryHealthStore()
    return _store


def reset_health_store_for_tests() -> None:
    global _store
    _store = None
