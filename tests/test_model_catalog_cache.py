import pytest

from workspace.model_catalog import ModelCatalogError, ModelInfo
from workspace.model_catalog_cache import (
    FRESH_TTL_SECONDS,
    MemoryCatalogCache,
    get_cached_provider_models,
)


@pytest.mark.asyncio
async def test_catalog_is_cached_and_reports_last_sync(monkeypatch):
    import workspace.model_catalog_cache as module

    now = 1_800_000_000.0
    monkeypatch.setattr(module.time, "time", lambda: now)
    store = MemoryCatalogCache()
    calls = 0

    async def fetcher(provider_id, *, api_key, base_url=None):
        nonlocal calls
        calls += 1
        return [ModelInfo("model-a", "Model A", "Provider")]

    first = await get_cached_provider_models(
        user_id="user-a", connection_id="connection-a",
        provider_id="openai", api_key="secret", fetcher=fetcher, store=store,
    )
    second = await get_cached_provider_models(
        user_id="user-a", connection_id="connection-a",
        provider_id="openai", api_key="rotated-secret", fetcher=fetcher, store=store,
    )

    assert calls == 1
    assert first.cache_hit is False
    assert second.cache_hit is True
    assert second.stale is False
    assert second.last_synced_at == first.last_synced_at
    assert second.models[0].id == "model-a"


@pytest.mark.asyncio
async def test_catalog_refresh_uses_stale_models_when_provider_fails(monkeypatch):
    import workspace.model_catalog_cache as module

    now = 1_800_000_000.0
    monkeypatch.setattr(module.time, "time", lambda: now)
    store = MemoryCatalogCache()

    async def initial_fetch(*args, **kwargs):
        return [ModelInfo("model-a", "Model A")]

    await get_cached_provider_models(
        user_id="user-a", connection_id="connection-a",
        provider_id="openai", api_key="secret", fetcher=initial_fetch, store=store,
    )

    async def failing_fetch(*args, **kwargs):
        raise ModelCatalogError("Provider model request timed out", provider="openai", retryable=True)

    stale = await get_cached_provider_models(
        user_id="user-a", connection_id="connection-a",
        provider_id="openai", api_key="secret", force_refresh=True,
        fetcher=failing_fetch, store=store,
    )

    assert stale.stale is True
    assert stale.cache_hit is True
    assert stale.models[0].id == "model-a"
    assert "timed out" in stale.warning


@pytest.mark.asyncio
async def test_catalog_cache_isolated_by_tenant_and_connection():
    store = MemoryCatalogCache()
    calls = []

    async def fetcher(provider_id, *, api_key, base_url=None):
        calls.append((provider_id, base_url))
        return [ModelInfo(f"model-{len(calls)}", f"Model {len(calls)}")]

    first = await get_cached_provider_models(
        user_id="user-a", connection_id="connection-a",
        provider_id="openai", api_key="secret", fetcher=fetcher, store=store,
    )
    other_tenant = await get_cached_provider_models(
        user_id="user-b", connection_id="connection-a",
        provider_id="openai", api_key="secret", fetcher=fetcher, store=store,
    )
    other_connection = await get_cached_provider_models(
        user_id="user-a", connection_id="connection-b",
        provider_id="openai", api_key="secret", fetcher=fetcher, store=store,
    )

    assert len(calls) == 3
    assert first.models[0].id != other_tenant.models[0].id
    assert first.models[0].id != other_connection.models[0].id


@pytest.mark.asyncio
async def test_force_refresh_bypasses_fresh_cache():
    store = MemoryCatalogCache()
    calls = 0

    async def fetcher(provider_id, *, api_key, base_url=None):
        nonlocal calls
        calls += 1
        return [ModelInfo(f"model-{calls}", f"Model {calls}")]

    args = dict(
        user_id="user-a", connection_id="connection-a",
        provider_id="openai", api_key="secret", fetcher=fetcher, store=store,
    )
    first = await get_cached_provider_models(**args)
    second = await get_cached_provider_models(**args, force_refresh=True)

    assert calls == 2
    assert first.models[0].id == "model-1"
    assert second.models[0].id == "model-2"
