"""Tenant-scoped provider fallback with adaptive fallback ordering."""
from __future__ import annotations

import asyncio
import hashlib
import math
import os
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol, TypeVar

from workspace.adapters.base import GenerationResult, ProviderAdapterError
from workspace.routing.health import HealthStore, ProviderHealth, get_health_store
from workspace.routing.usage import UsageStore, get_usage_store

T = TypeVar("T", bound=GenerationResult)
MAX_FALLBACK_ROUTES = 3
MAX_COOLDOWN_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class FallbackCandidate:
    connection_id: str
    model_id: str


@dataclass(frozen=True)
class RouteAttempt:
    connection_id: str
    model_id: str
    outcome: str


class CooldownStoreError(RuntimeError):
    """Shared routing state is unavailable; production must fail closed."""


class CooldownStore(Protocol):
    async def remaining(self, user_id: str, candidate: FallbackCandidate) -> int: ...
    async def set(self, user_id: str, candidate: FallbackCandidate, seconds: int) -> None: ...
    async def clear(self, user_id: str, candidate: FallbackCandidate) -> None: ...


def _key(user_id: str, candidate: FallbackCandidate) -> str:
    tenant = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    model = hashlib.sha256(candidate.model_id.encode("utf-8")).hexdigest()
    return f"apeiron:provider-cooldown:v1:{tenant}:{candidate.connection_id}:{model}"


class MemoryCooldownStore:
    """Development/test-only cooldown store; not shared between workers."""

    def __init__(self) -> None:
        self._expires: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def remaining(self, user_id: str, candidate: FallbackCandidate) -> int:
        key = _key(user_id, candidate)
        async with self._lock:
            expires = self._expires.get(key, 0)
            left = max(0, math.ceil(expires - time.monotonic()))
            if not left:
                self._expires.pop(key, None)
            return left

    async def set(self, user_id: str, candidate: FallbackCandidate, seconds: int) -> None:
        key = _key(user_id, candidate)
        async with self._lock:
            self._expires[key] = time.monotonic() + max(1, min(seconds, MAX_COOLDOWN_SECONDS))

    async def clear(self, user_id: str, candidate: FallbackCandidate) -> None:
        async with self._lock:
            self._expires.pop(_key(user_id, candidate), None)


class RedisCooldownStore:
    """Redis-backed cooldowns shared by all Apeiron API workers."""

    def __init__(self, redis_url: str) -> None:
        from redis.asyncio import Redis
        self._client = Redis.from_url(
            redis_url, decode_responses=True,
            socket_connect_timeout=2, socket_timeout=2,
        )

    async def remaining(self, user_id: str, candidate: FallbackCandidate) -> int:
        try:
            ttl = await self._client.ttl(_key(user_id, candidate))
            return max(0, int(ttl)) if ttl > 0 else 0
        except Exception as exc:
            raise CooldownStoreError("Redis cooldown lookup failed") from exc

    async def set(self, user_id: str, candidate: FallbackCandidate, seconds: int) -> None:
        try:
            await self._client.set(
                _key(user_id, candidate), "1",
                ex=max(1, min(int(seconds), MAX_COOLDOWN_SECONDS)),
            )
        except Exception as exc:
            raise CooldownStoreError("Redis cooldown update failed") from exc

    async def clear(self, user_id: str, candidate: FallbackCandidate) -> None:
        try:
            await self._client.delete(_key(user_id, candidate))
        except Exception as exc:
            raise CooldownStoreError("Redis cooldown clear failed") from exc


_store: CooldownStore | None = None


def get_cooldown_store() -> CooldownStore:
    global _store
    if _store is not None:
        return _store
    redis_url = os.getenv("REDIS_URL", "").strip()
    if redis_url:
        _store = RedisCooldownStore(redis_url)
    elif os.getenv("APP_ENV", "development").strip().lower() == "production":
        raise CooldownStoreError("REDIS_URL is required for production fallback routing")
    else:
        _store = MemoryCooldownStore()
    return _store


def reset_cooldown_store_for_tests() -> None:
    global _store
    _store = None


def _default_cooldown(error: ProviderAdapterError) -> int:
    if error.retry_after_seconds is not None:
        return max(1, min(int(math.ceil(error.retry_after_seconds)), MAX_COOLDOWN_SECONDS))
    if error.status_code == 429:
        return 60
    if error.status_code is not None and error.status_code >= 500:
        return 10
    return 5


def _health_score(health: ProviderHealth) -> float:
    """Smoothed reliability score with a bounded latency penalty.

    A Beta(2, 2) prior prevents one lucky request from dominating routing.
    The latency penalty is capped so a slow but reliable provider remains
    preferable to a fast provider with a poor success history.
    """
    rate = (health.successes + 2) / (health.attempts + 4)
    latency = health.average_latency_ms or 0.0
    latency_penalty = min(max(latency, 0.0) / 60_000.0, 0.20)
    return rate - latency_penalty


async def order_fallback_candidates(
    user_id: str,
    candidates: list[FallbackCandidate],
    health_store: HealthStore,
) -> list[FallbackCandidate]:
    """Keep the user's primary route fixed; rank only configured fallbacks."""
    if len(candidates) < 3:
        return candidates
    primary, fallbacks = candidates[0], candidates[1:]
    scored: list[tuple[float, int, FallbackCandidate]] = []
    for index, candidate in enumerate(fallbacks):
        try:
            health = await health_store.get(user_id, candidate)
            score = _health_score(health)
        except Exception:
            # Missing/unavailable telemetry must preserve user-configured order.
            return candidates
        scored.append((score, index, candidate))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [primary, *(item[2] for item in scored)]


class FallbackRoutingError(RuntimeError):
    def __init__(
        self, message: str, *,
        last_error: ProviderAdapterError | None, attempts: int,
    ) -> None:
        super().__init__(message)
        self.last_error = last_error
        self.attempts = attempts


async def generate_with_fallback(
    *,
    user_id: str,
    candidates: list[FallbackCandidate],
    dispatch: Callable[[FallbackCandidate], Awaitable[T]],
    cooldown_store: CooldownStore,
    health_store: HealthStore | None = None,
    usage_store: UsageStore | None = None,
) -> tuple[T, int]:
    """Try only explicitly configured tenant-owned routes, at most once each."""
    if not candidates:
        raise FallbackRoutingError("No provider routes configured", last_error=None, attempts=0)
    if len(candidates) > MAX_FALLBACK_ROUTES + 1:
        raise ValueError("Too many provider fallback candidates")
    connection_ids = [item.connection_id for item in candidates]
    if len(connection_ids) != len(set(connection_ids)):
        raise ValueError("Provider fallback candidates must use unique connections")

    health = health_store
    if health is None:
        try:
            health = get_health_store()
        except Exception:
            health = None

    # The primary route always retains the user's explicit priority. Only
    # secondary routes are adaptively ranked using this tenant's own history.
    if health is not None:
        candidates = await order_fallback_candidates(user_id, candidates, health)

    usage = usage_store
    if usage is None:
        try:
            usage = get_usage_store()
        except Exception:
            usage = None

    last_error: ProviderAdapterError | None = None
    attempted = 0
    cooling = 0

    for candidate in candidates:
        if await cooldown_store.remaining(user_id, candidate) > 0:
            cooling += 1
            continue
        attempted += 1
        started = time.monotonic()
        try:
            result = await dispatch(candidate)
        except ProviderAdapterError as exc:
            elapsed_ms = (time.monotonic() - started) * 1000
            if health is not None:
                try:
                    await health.record(user_id, candidate, success=False, latency_ms=elapsed_ms)
                except Exception:
                    pass
            last_error = exc
            if not exc.retryable:
                raise FallbackRoutingError(
                    "Provider rejected the request and is not eligible for automatic retry",
                    last_error=exc, attempts=attempted,
                ) from None
            await cooldown_store.set(user_id, candidate, _default_cooldown(exc))
            continue
        elapsed_ms = (time.monotonic() - started) * 1000
        if health is not None:
            try:
                await health.record(user_id, candidate, success=True, latency_ms=elapsed_ms)
            except Exception:
                pass
        rate_limit = result.rate_limit
        exhausted_resets = []
        if rate_limit is not None:
            if rate_limit.requests_remaining == 0 and rate_limit.requests_reset_seconds is not None:
                exhausted_resets.append(rate_limit.requests_reset_seconds)
            if rate_limit.tokens_remaining == 0 and rate_limit.tokens_reset_seconds is not None:
                exhausted_resets.append(rate_limit.tokens_reset_seconds)
        if exhausted_resets:
            # Honor only explicit upstream zero-remaining counters and reset values.
            cooldown_seconds = min(MAX_COOLDOWN_SECONDS, max(1, math.ceil(max(exhausted_resets))))
            await cooldown_store.set(user_id, candidate, cooldown_seconds)
        else:
            await cooldown_store.clear(user_id, candidate)
        if usage is not None:
            try:
                await usage.record(user_id, candidate, result.usage)
            except Exception:
                # Usage telemetry must never turn a successful model response into a failure.
                pass
        return result, attempted

    if attempted == 0 and cooling == len(candidates):
        raise FallbackRoutingError(
            "All configured provider routes are cooling down", last_error=None, attempts=0,
        )
    raise FallbackRoutingError(
        "All eligible provider routes failed", last_error=last_error, attempts=attempted,
    )
