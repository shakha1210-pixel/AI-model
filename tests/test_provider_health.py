import pytest

from workspace.routing.fallback import FallbackCandidate
from workspace.routing.health import MemoryHealthStore


@pytest.mark.asyncio
async def test_health_store_tracks_success_rate_and_average_latency():
    store = MemoryHealthStore()
    route = FallbackCandidate("connection-a", "model-a")
    await store.record("user-a", route, success=True, latency_ms=100)
    await store.record("user-a", route, success=False, latency_ms=300)

    health = await store.get("user-a", route)
    assert health.successes == 1
    assert health.failures == 1
    assert health.attempts == 2
    assert health.success_rate == 0.5
    assert health.average_latency_ms == 200


@pytest.mark.asyncio
async def test_health_store_is_tenant_scoped():
    store = MemoryHealthStore()
    route = FallbackCandidate("connection-a", "model-a")
    await store.record("user-a", route, success=True, latency_ms=25)

    assert (await store.get("user-a", route)).attempts == 1
    assert (await store.get("user-b", route)).attempts == 0


@pytest.mark.asyncio
async def test_health_store_does_not_mix_models_on_same_connection():
    store = MemoryHealthStore()
    route_a = FallbackCandidate("connection-a", "model-a")
    route_b = FallbackCandidate("connection-a", "model-b")
    await store.record("user-a", route_a, success=True, latency_ms=25)

    assert (await store.get("user-a", route_a)).attempts == 1
    assert (await store.get("user-a", route_b)).attempts == 0
