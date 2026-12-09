import asyncio

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import workspace.api.connections as connections_api
import workspace.api.embeddings as embeddings_api
import workspace.api.vector_spaces as vector_spaces_api
from auth import get_current_user
from database import Base, ProviderConnection, User, VectorSpace
from workspace.adapters.base import EmbeddingResult, GenerationResult, Usage
from workspace.credentials.encryption import decrypt_api_key
from workspace.model_catalog import ModelCatalogUnsupported, ModelInfo


@pytest.fixture
def api_context(monkeypatch):
    monkeypatch.setenv(
        "PROVIDER_CREDENTIALS_ENCRYPTION_KEY",
        Fernet.generate_key().decode("ascii"),
    )
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    user = User(id="user-1", email="user@example.test")
    with TestingSession() as db:
        db.add(user)
        db.commit()

    def override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(connections_api.router)
    app.include_router(embeddings_api.router)
    app.include_router(vector_spaces_api.router)
    app.dependency_overrides[connections_api.get_db] = override_db
    app.dependency_overrides[embeddings_api.get_db] = override_db
    app.dependency_overrides[vector_spaces_api.get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)
    yield client, TestingSession, user, app
    engine.dispose()


def _create_openai_connection(client):
    return client.post(
        "/api/workspace/connections",
        json={
            "provider_id": "openai",
            "display_name": "Personal OpenAI",
            "api_key": "sk-private-test-value",
        },
    )


def test_create_and_list_never_return_api_key_or_ciphertext(api_context):
    client, TestingSession, user, _ = api_context

    created = _create_openai_connection(client)
    assert created.status_code == 201
    payload = created.json()
    assert payload["provider_id"] == "openai"
    assert payload["display_name"] == "Personal OpenAI"
    assert "api_key" not in payload
    assert "encrypted_api_key" not in payload

    with TestingSession() as db:
        row = db.query(ProviderConnection).filter_by(user_id=user.id).one()
        assert row.encrypted_api_key != "sk-private-test-value"
        assert decrypt_api_key(row.encrypted_api_key) == "sk-private-test-value"

    listed = client.get("/api/workspace/connections")
    assert listed.status_code == 200
    assert len(listed.json()["connections"]) == 1
    assert "encrypted_api_key" not in listed.text
    assert "sk-private-test-value" not in listed.text


def test_custom_provider_requires_a_safe_base_url(api_context):
    client, _, _, _ = api_context
    response = client.post(
        "/api/workspace/connections",
        json={
            "provider_id": "custom_openai",
            "display_name": "Local endpoint",
            "api_key": "custom-secret",
            "base_url": "https://localhost/v1",
        },
    )
    assert response.status_code == 422


def test_delete_is_scoped_to_authenticated_owner(api_context):
    client, TestingSession, user, app = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]

    other_user = User(id="user-2", email="other@example.test")
    app.dependency_overrides[get_current_user] = lambda: other_user
    deleted = client.delete(f"/api/workspace/connections/{connection_id}")

    assert deleted.status_code == 404
    with TestingSession() as db:
        assert db.query(ProviderConnection).filter_by(id=connection_id).one()
        assert db.query(ProviderConnection).filter_by(user_id=user.id).count() == 1


def test_connection_test_uses_decrypted_key_but_never_returns_it(api_context, monkeypatch):
    client, _, _, _ = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]
    captured = {}

    class FakeAdapter:
        async def generate(self, request, *, api_key, base_url=None):
            captured["api_key"] = api_key
            captured["base_url"] = base_url
            return GenerationResult(
                text="OK",
                model=request.model,
                provider="openai",
                finish_reason="stop",
                usage=Usage(input_tokens=3, output_tokens=1, total_tokens=4),
            )

    monkeypatch.setattr(
        connections_api, "get_provider_adapter", lambda provider_id: FakeAdapter()
    )
    response = client.post(
        f"/api/workspace/connections/{connection_id}/test",
        json={"model": "gpt-test"},
    )

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert captured["api_key"] == "sk-private-test-value"
    assert "sk-private-test-value" not in response.text
    assert "encrypted_api_key" not in response.text


def test_unknown_provider_is_rejected(api_context):
    client, _, _, _ = api_context
    response = client.post(
        "/api/workspace/connections",
        json={
            "provider_id": "unknown",
            "display_name": "Unknown",
            "api_key": "secret",
        },
    )
    assert response.status_code == 422



def test_model_discovery_returns_normalized_models_without_credentials(api_context, monkeypatch):
    client, _, _, _ = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]

    async def fake_catalog(provider_id, *, api_key, base_url=None):
        assert provider_id == "openai"
        assert api_key == "sk-private-test-value"
        return [ModelInfo("gpt-test", "GPT Test", "OpenAI")]

    monkeypatch.setattr(connections_api, "list_provider_models", fake_catalog)
    response = client.get(f"/api/workspace/connections/{connection_id}/models")

    assert response.status_code == 200
    payload = response.json()
    assert payload["catalog_supported"] is True
    assert payload["models"] == [
        {"id": "gpt-test", "name": "GPT Test", "owned_by": "OpenAI"}
    ]
    assert "sk-private-test-value" not in response.text
    assert "encrypted_api_key" not in response.text


def test_model_discovery_supports_manual_fallback(api_context, monkeypatch):
    client, _, _, _ = api_context
    created = client.post(
        "/api/workspace/connections",
        json={
            "provider_id": "perplexity",
            "display_name": "Perplexity",
            "api_key": "perplexity-test-key",
        },
    )
    connection_id = created.json()["id"]

    async def unsupported(*args, **kwargs):
        raise ModelCatalogUnsupported("Enter a model ID manually.")

    monkeypatch.setattr(connections_api, "list_provider_models", unsupported)
    response = client.get(f"/api/workspace/connections/{connection_id}/models")

    assert response.status_code == 200
    assert response.json()["catalog_supported"] is False
    assert response.json()["manual_entry_supported"] is True
    assert response.json()["models"] == []


def test_model_discovery_is_scoped_to_connection_owner(api_context):
    client, _, _, app = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]
    app.dependency_overrides[get_current_user] = lambda: User(
        id="another-user", email="another@example.test"
    )

    response = client.get(f"/api/workspace/connections/{connection_id}/models")

    assert response.status_code == 404


def test_freellmapi_connection_requires_and_stores_safe_gateway_url(api_context, monkeypatch):
    client, TestingSession, user, _ = api_context
    monkeypatch.setattr(
        connections_api,
        "validate_public_https_base_url",
        lambda value: value.rstrip("/"),
    )
    response = client.post(
        "/api/workspace/connections",
        json={
            "provider_id": "freellmapi",
            "display_name": "My FreeLLMAPI gateway",
            "api_key": "gateway-secret",
            "base_url": "https://llm-gateway.example.test/v1/",
        },
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["provider_id"] == "freellmapi"
    assert payload["base_url"] == "https://llm-gateway.example.test/v1"
    assert "gateway-secret" not in response.text

    with TestingSession() as db:
        row = db.query(ProviderConnection).filter_by(user_id=user.id).one()
        assert row.provider_id == "freellmapi"
        assert decrypt_api_key(row.encrypted_api_key) == "gateway-secret"


def test_freellmapi_connection_rejects_private_gateway_url(api_context):
    client, _, _, _ = api_context
    response = client.post(
        "/api/workspace/connections",
        json={
            "provider_id": "freellmapi",
            "display_name": "Unsafe local gateway",
            "api_key": "gateway-secret",
            "base_url": "https://127.0.0.1/v1",
        },
    )
    assert response.status_code == 422


def test_freellmapi_model_catalog_uses_saved_gateway_endpoint(api_context, monkeypatch):
    client, _, _, _ = api_context
    monkeypatch.setattr(
        connections_api,
        "validate_public_https_base_url",
        lambda value: value.rstrip("/"),
    )
    created = client.post(
        "/api/workspace/connections",
        json={
            "provider_id": "freellmapi",
            "display_name": "FreeLLMAPI",
            "api_key": "gateway-secret",
            "base_url": "https://gateway.example.test/v1",
        },
    )
    connection_id = created.json()["id"]
    captured = {}

    async def fake_catalog(provider_id, *, api_key, base_url=None):
        captured.update(provider_id=provider_id, api_key=api_key, base_url=base_url)
        return [ModelInfo("auto", "Automatic routing", "FreeLLMAPI")]

    monkeypatch.setattr(connections_api, "list_provider_models", fake_catalog)
    response = client.get(f"/api/workspace/connections/{connection_id}/models")

    assert response.status_code == 200
    assert response.json()["models"][0]["id"] == "auto"
    assert captured == {
        "provider_id": "freellmapi",
        "api_key": "gateway-secret",
        "base_url": "https://gateway.example.test/v1",
    }
    assert "gateway-secret" not in response.text



def test_embeddings_endpoint_uses_owned_connection_and_returns_openai_shape(api_context, monkeypatch):
    client, _, _, _ = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]
    captured = {}

    class FakeEmbeddingAdapter:
        async def embed(self, request, *, api_key, base_url=None):
            captured.update(model=request.model, inputs=request.inputs, api_key=api_key, base_url=base_url)
            return EmbeddingResult(
                model=request.model,
                provider="openai",
                embeddings=[[0.1, 0.2], [0.3, 0.4]],
                usage=Usage(input_tokens=6, total_tokens=6),
            )

    class FakeUsageStore:
        async def record(self, user_id, candidate, usage):
            captured["usage_record"] = (user_id, candidate.connection_id, candidate.model_id, usage.total_tokens)

    monkeypatch.setattr(embeddings_api, "get_provider_adapter", lambda provider_id: FakeEmbeddingAdapter())
    monkeypatch.setattr(embeddings_api, "get_usage_store", lambda: FakeUsageStore())

    response = client.post(
        f"/api/workspace/connections/{connection_id}/embeddings",
        json={"model": "text-embedding-test", "input": ["first", "second"]},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["object"] == "list"
    assert payload["data"] == [
        {"object": "embedding", "index": 0, "embedding": [0.1, 0.2]},
        {"object": "embedding", "index": 1, "embedding": [0.3, 0.4]},
    ]
    assert payload["usage"] == {"prompt_tokens": 6, "total_tokens": 6}
    assert captured["api_key"] == "sk-private-test-value"
    assert captured["inputs"] == ["first", "second"]
    assert captured["usage_record"] == ("user-1", connection_id, "text-embedding-test", 6)
    assert "sk-private-test-value" not in response.text


def test_embeddings_endpoint_is_scoped_to_connection_owner(api_context):
    client, _, _, app = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]
    app.dependency_overrides[get_current_user] = lambda: User(
        id="different-user", email="different@example.test"
    )

    response = client.post(
        f"/api/workspace/connections/{connection_id}/embeddings",
        json={"model": "embed-test", "input": "private text"},
    )
    assert response.status_code == 404


def test_embeddings_endpoint_rejects_oversized_batches(api_context):
    client, _, _, _ = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]
    response = client.post(
        f"/api/workspace/connections/{connection_id}/embeddings",
        json={"model": "embed-test", "input": ["text"] * 65},
    )
    assert response.status_code == 422



def test_successful_embedding_registers_actual_vector_space_and_is_idempotent(api_context, monkeypatch):
    client, TestingSession, user, _ = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]

    class FakeEmbeddingAdapter:
        async def embed(self, request, *, api_key, base_url=None):
            return EmbeddingResult(
                model=request.model,
                provider="openai",
                embeddings=[[0.1, 0.2, 0.3]],
                usage=Usage(input_tokens=2, total_tokens=2),
            )

    class FakeUsageStore:
        async def record(self, *args, **kwargs):
            return None

    monkeypatch.setattr(embeddings_api, "get_provider_adapter", lambda provider_id: FakeEmbeddingAdapter())
    monkeypatch.setattr(embeddings_api, "get_usage_store", lambda: FakeUsageStore())

    for _ in range(2):
        response = client.post(
            f"/api/workspace/connections/{connection_id}/embeddings",
            json={"model": "embed-model-v1", "input": "hello"},
        )
        assert response.status_code == 200
        assert response.json()["vector_space"]["dimensions"] == 3
        assert response.json()["vector_space"]["task_type"] is None
        assert response.json()["vector_space"]["input_type"] is None

    with TestingSession() as db:
        rows = db.query(VectorSpace).filter_by(user_id=user.id).all()
        assert len(rows) == 1
        assert rows[0].provider_connection_id == connection_id
        assert rows[0].model_id == "embed-model-v1"
        assert rows[0].dimensions == 3


def test_vector_space_list_and_delete_are_tenant_scoped(api_context):
    client, TestingSession, user, app = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]
    with TestingSession() as db:
        space = VectorSpace(
            user_id=user.id,
            provider_connection_id=connection_id,
            provider_id="openai",
            model_id="embed-model",
            dimensions=1536,
            task_type="DEFAULT",
        )
        db.add(space)
        db.commit()
        db.refresh(space)
        space_id = space.id

    listed = client.get("/api/workspace/vector-spaces")
    assert listed.status_code == 200
    assert listed.json()["vector_spaces"][0]["dimensions"] == 1536

    app.dependency_overrides[get_current_user] = lambda: User(
        id="another-user", email="another@example.test"
    )
    assert client.get("/api/workspace/vector-spaces").json()["vector_spaces"] == []
    denied = client.delete(f"/api/workspace/vector-spaces/{space_id}")
    assert denied.status_code == 404

    app.dependency_overrides[get_current_user] = lambda: user
    deleted = client.delete(f"/api/workspace/vector-spaces/{space_id}")
    assert deleted.status_code == 200
    assert deleted.json()["status"] == "deleted"



def test_deleting_provider_connection_removes_its_vector_space_metadata(api_context, monkeypatch):
    client, TestingSession, user, _ = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]
    with TestingSession() as db:
        db.add(VectorSpace(
            user_id=user.id,
            provider_connection_id=connection_id,
            provider_id="openai",
            model_id="embed-model",
            dimensions=3,
            task_type="DEFAULT",
        ))
        db.commit()

    response = client.delete(f"/api/workspace/connections/{connection_id}")
    assert response.status_code == 200
    with TestingSession() as db:
        assert db.query(VectorSpace).filter_by(
            provider_connection_id=connection_id
        ).count() == 0



def test_embeddings_endpoint_forwards_input_type_and_tracks_distinct_spaces(api_context, monkeypatch):
    client, TestingSession, user, _ = api_context
    created = _create_openai_connection(client)
    connection_id = created.json()["id"]
    captured = []

    class FakeEmbeddingAdapter:
        async def embed(self, request, *, api_key, base_url=None):
            captured.append(request.input_type)
            return EmbeddingResult(
                model=request.model, provider="openai", embeddings=[[0.1, 0.2, 0.3]],
                usage=Usage(input_tokens=2, total_tokens=2),
            )

    class FakeUsageStore:
        async def record(self, *args, **kwargs):
            return None

    monkeypatch.setattr(embeddings_api, "get_provider_adapter", lambda provider_id: FakeEmbeddingAdapter())
    monkeypatch.setattr(embeddings_api, "get_usage_store", lambda: FakeUsageStore())

    for input_type in ("query", "passage"):
        response = client.post(
            f"/api/workspace/connections/{connection_id}/embeddings",
            json={"model": "asymmetric-embed", "input": "hello", "input_type": input_type},
        )
        assert response.status_code == 200
        assert response.json()["vector_space"]["input_type"] == input_type

    assert captured == ["query", "passage"]
    with TestingSession() as db:
        spaces = db.query(VectorSpace).filter_by(user_id=user.id, model_id="asymmetric-embed").all()
        assert {space.input_type for space in spaces} == {"query", "passage"}
        assert len(spaces) == 2


def test_embeddings_endpoint_rejects_conflicting_hints(api_context):
    client, _, _, _ = api_context
    created = _create_openai_connection(client)
    response = client.post(
        f"/api/workspace/connections/{created.json()['id']}/embeddings",
        json={"model": "embed-test", "input": "hello", "input_type": "query", "task_type": "RETRIEVAL_QUERY"},
    )
    assert response.status_code == 422


def test_gemini_connection_rejects_input_type(api_context):
    client, _, _, _ = api_context
    created = client.post(
        "/api/workspace/connections",
        json={"provider_id": "google", "display_name": "Gemini", "api_key": "gemini-key"},
    )
    response = client.post(
        f"/api/workspace/connections/{created.json()['id']}/embeddings",
        json={"model": "gemini-embedding-001", "input": "hello", "input_type": "query"},
    )
    assert response.status_code == 422
