import pytest

from workspace.adapters.base import Usage
from workspace.routing.fallback import FallbackCandidate
from workspace.routing.usage import MemoryUsageStore


@pytest.mark.asyncio
async def test_usage_store_counts_provider_reported_tokens_and_requests():
    store = MemoryUsageStore()
    route = FallbackCandidate("connection-a", "model-a")

    await store.record("tenant-a", route, Usage(input_tokens=12, output_tokens=8))
    await store.record("tenant-a", route, None)

    totals = await store.get("tenant-a", route)
    assert totals.requests == 2
    assert totals.requests_with_usage == 1
    assert totals.input_tokens == 12
    assert totals.output_tokens == 8
    assert totals.total_tokens == 20


@pytest.mark.asyncio
async def test_usage_store_does_not_invent_token_counts_when_provider_omits_usage():
    store = MemoryUsageStore()
    route = FallbackCandidate("connection-a", "model-a")

    await store.record("tenant-a", route, None)
    totals = await store.get("tenant-a", route)

    assert totals.requests == 1
    assert totals.requests_with_usage == 0
    assert totals.public_dict()["total_tokens"] is None


@pytest.mark.asyncio
async def test_usage_store_isolated_by_tenant_connection_and_model():
    store = MemoryUsageStore()
    route = FallbackCandidate("connection-a", "model-a")
    await store.record("tenant-a", route, Usage(total_tokens=50))

    assert (await store.get("tenant-a", route)).total_tokens == 50
    assert (await store.get("tenant-b", route)).requests == 0
    assert (await store.get("tenant-a", FallbackCandidate("connection-b", "model-a"))).requests == 0
    assert (await store.get("tenant-a", FallbackCandidate("connection-a", "model-b"))).requests == 0


@pytest.mark.asyncio
async def test_usage_store_supports_explicit_day_lookup():
    store = MemoryUsageStore()
    route = FallbackCandidate("connection-a", "model-a")
    await store.record("tenant-a", route, Usage(total_tokens=7))
    today = await store.get("tenant-a", route)
    explicit = await store.get("tenant-a", route, day=__import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%d"))
    assert explicit.total_tokens == today.total_tokens == 7
