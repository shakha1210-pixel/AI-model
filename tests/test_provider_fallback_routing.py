import pytest

from workspace.adapters.base import GenerationResult, ProviderAdapterError
from workspace.routing.fallback import (
    FallbackCandidate,
    FallbackRoutingError,
    MemoryCooldownStore,
    generate_with_fallback,
)
from workspace.routing.health import MemoryHealthStore


def _result(provider: str) -> GenerationResult:
    return GenerationResult(text="ok", model="m", provider=provider)


@pytest.mark.asyncio
async def test_fallback_uses_only_explicit_candidates_and_succeeds_on_next_route():
    store = MemoryCooldownStore()
    candidates = [
        FallbackCandidate("connection-a", "model-a"),
        FallbackCandidate("connection-b", "model-b"),
    ]
    seen = []

    async def dispatch(route):
        seen.append(route.connection_id)
        if route.connection_id == "connection-a":
            raise ProviderAdapterError(
                "rate limited", provider="provider-a", status_code=429,
                retryable=True, retry_after_seconds=12,
            )
        return _result("provider-b")

    result, attempts = await generate_with_fallback(
        user_id="tenant-1", candidates=candidates, dispatch=dispatch, cooldown_store=store
    )
    assert result.provider == "provider-b"
    assert attempts == 2
    assert seen == ["connection-a", "connection-b"]
    assert await store.remaining("tenant-1", candidates[0]) > 0


@pytest.mark.asyncio
async def test_cooldown_is_tenant_scoped_and_skips_only_matching_tenant_route():
    store = MemoryCooldownStore()
    route = FallbackCandidate("shared-id-for-test", "model-a")
    await store.set("tenant-1", route, 30)
    assert await store.remaining("tenant-1", route) > 0
    assert await store.remaining("tenant-2", route) == 0


@pytest.mark.asyncio
async def test_success_clears_previous_cooldown():
    route = FallbackCandidate("connection-a", "model-a")

    class ProbeCooldownStore(MemoryCooldownStore):
        async def remaining(self, user_id, candidate):
            return 0

    probe_store = ProbeCooldownStore()
    await probe_store.set("tenant-1", route, 30)

    async def dispatch(_):
        return _result("provider-a")

    result, attempts = await generate_with_fallback(
        user_id="tenant-1", candidates=[route], dispatch=dispatch, cooldown_store=probe_store
    )
    assert result.provider == "provider-a"
    assert attempts == 1
    assert await probe_store.remaining("tenant-1", route) == 0


@pytest.mark.asyncio
async def test_non_retryable_errors_do_not_fall_through_to_other_provider():
    store = MemoryCooldownStore()
    candidates = [
        FallbackCandidate("connection-a", "model-a"),
        FallbackCandidate("connection-b", "model-b"),
    ]
    seen = []

    async def dispatch(route):
        seen.append(route.connection_id)
        raise ProviderAdapterError("invalid request", provider="provider-a", status_code=400)

    with pytest.raises(FallbackRoutingError) as raised:
        await generate_with_fallback(
            user_id="tenant-1", candidates=candidates, dispatch=dispatch, cooldown_store=store
        )
    assert raised.value.attempts == 1
    assert seen == ["connection-a"]


@pytest.mark.asyncio
async def test_all_cooling_routes_return_no_provider_error():
    store = MemoryCooldownStore()
    routes = [FallbackCandidate("connection-a", "model-a")]
    await store.set("tenant-1", routes[0], 30)

    async def dispatch(_):
        raise AssertionError("A cooling route must not be called")

    with pytest.raises(FallbackRoutingError) as raised:
        await generate_with_fallback(
            user_id="tenant-1", candidates=routes, dispatch=dispatch, cooldown_store=store
        )
    assert raised.value.last_error is None
    assert raised.value.attempts == 0


@pytest.mark.asyncio
async def test_adaptive_routing_keeps_primary_and_ranks_healthy_fallback_first():
    health = MemoryHealthStore()
    primary = FallbackCandidate("primary", "model-p")
    unreliable = FallbackCandidate("fallback-a", "model-a")
    reliable = FallbackCandidate("fallback-b", "model-b")

    for _ in range(8):
        await health.record("tenant-1", unreliable, success=False, latency_ms=100)
        await health.record("tenant-1", reliable, success=True, latency_ms=200)

    seen = []

    async def dispatch(route):
        seen.append(route.connection_id)
        if route.connection_id == "primary":
            raise ProviderAdapterError(
                "temporarily unavailable", provider="primary", status_code=503, retryable=True
            )
        return _result(route.connection_id)

    result, _ = await generate_with_fallback(
        user_id="tenant-1",
        candidates=[primary, unreliable, reliable],
        dispatch=dispatch,
        cooldown_store=MemoryCooldownStore(),
        health_store=health,
    )

    assert result.provider == "fallback-b"
    assert seen == ["primary", "fallback-b"]


@pytest.mark.asyncio
async def test_adaptive_routing_does_not_use_another_tenants_health():
    health = MemoryHealthStore()
    primary = FallbackCandidate("primary", "model-p")
    first = FallbackCandidate("fallback-a", "model-a")
    second = FallbackCandidate("fallback-b", "model-b")
    for _ in range(10):
        await health.record("tenant-other", first, success=False, latency_ms=10)
        await health.record("tenant-other", second, success=True, latency_ms=10)

    from workspace.routing.fallback import order_fallback_candidates
    ordered = await order_fallback_candidates("tenant-current", [primary, first, second], health)
    assert ordered == [primary, first, second]



@pytest.mark.asyncio
async def test_explicit_zero_remaining_header_sets_route_cooldown():
    from workspace.adapters.base import RateLimitInfo

    route = FallbackCandidate("connection-a", "model-a")
    store = MemoryCooldownStore()

    async def dispatch(_):
        return GenerationResult(
            text="ok", model="m", provider="provider-a",
            rate_limit=RateLimitInfo(requests_remaining=0, requests_reset_seconds=30),
        )

    await generate_with_fallback(
        user_id="tenant-1", candidates=[route], dispatch=dispatch, cooldown_store=store
    )
    assert await store.remaining("tenant-1", route) > 0


@pytest.mark.asyncio
async def test_unknown_rate_limit_headers_do_not_create_route_cooldown():
    route = FallbackCandidate("connection-a", "model-a")
    store = MemoryCooldownStore()

    async def dispatch(_):
        return _result("provider-a")

    await generate_with_fallback(
        user_id="tenant-1", candidates=[route], dispatch=dispatch, cooldown_store=store
    )
    assert await store.remaining("tenant-1", route) == 0
