import datetime

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
import google_docs_tool
from workspace.credentials.encryption import CredentialEncryptionError, decrypt_secret, encrypt_secret


@pytest.fixture
def isolated_google_docs_db(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    database.Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(google_docs_tool, "SessionLocal", factory)
    monkeypatch.setenv(
        "GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY",
        Fernet.generate_key().decode("ascii"),
    )
    yield factory
    engine.dispose()


def test_google_docs_tokens_are_persisted_encrypted(isolated_google_docs_db):
    session_id = "docs-session-persistent"
    expires_at = datetime.datetime.utcnow() + datetime.timedelta(hours=1)

    google_docs_tool._persist_tokens(
        session_id,
        "ya29.access-token-secret",
        expires_at,
        "1//refresh-token-secret",
    )

    with isolated_google_docs_db() as db:
        row = db.get(database.GoogleDocsCredential, session_id)
        assert row is not None
        assert "ya29.access-token-secret" not in row.encrypted_access_token
        assert "refresh-token-secret" not in row.encrypted_refresh_token

    loaded = google_docs_tool._load_credential(session_id)
    assert loaded is not None
    assert google_docs_tool._decrypt_access_token(loaded) == "ya29.access-token-secret"
    assert google_docs_tool._decrypt_refresh_token(loaded) == "1//refresh-token-secret"
    assert google_docs_tool.is_connected(session_id)


def test_google_docs_refresh_token_is_preserved_when_google_omits_new_one(
    isolated_google_docs_db,
):
    session_id = "docs-session-refresh"
    expires_at = datetime.datetime.utcnow() + datetime.timedelta(hours=1)
    google_docs_tool._persist_tokens(session_id, "access-old", expires_at, "refresh-stable")
    google_docs_tool._persist_tokens(
        session_id,
        "access-new",
        expires_at + datetime.timedelta(hours=1),
    )

    loaded = google_docs_tool._load_credential(session_id)
    assert google_docs_tool._decrypt_access_token(loaded) == "access-new"
    assert google_docs_tool._decrypt_refresh_token(loaded) == "refresh-stable"


def test_google_docs_token_decryption_fails_closed_on_wrong_key(
    isolated_google_docs_db, monkeypatch
):
    session_id = "docs-session-wrong-key"
    google_docs_tool._persist_tokens(
        session_id,
        "sensitive-access-token",
        datetime.datetime.utcnow() + datetime.timedelta(hours=1),
        "sensitive-refresh-token",
    )
    monkeypatch.setenv(
        "GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY",
        Fernet.generate_key().decode("ascii"),
    )

    loaded = google_docs_tool._load_credential(session_id)
    with pytest.raises(google_docs_tool.HTTPException) as exc:
        google_docs_tool._decrypt_access_token(loaded)
    assert exc.value.status_code == 503


def test_generic_secret_encryption_requires_its_own_configured_key(monkeypatch):
    monkeypatch.delenv("GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY", raising=False)
    with pytest.raises(CredentialEncryptionError):
        encrypt_secret("token", "GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY")

    monkeypatch.setenv(
        "GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY",
        Fernet.generate_key().decode("ascii"),
    )
    ciphertext = encrypt_secret("token", "GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY")
    assert decrypt_secret(ciphertext, "GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY") == "token"



def test_google_docs_session_owner_check_rejects_missing_and_foreign_sessions(monkeypatch):
    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", True)
    monkeypatch.setattr(google_docs_tool, "get_session_owner", lambda session_id: None, raising=False)
    user = type("User", (), {"id": "user-a"})()
    with pytest.raises(google_docs_tool.HTTPException) as missing:
        google_docs_tool._assert_session_owner("missing-session", user)
    assert missing.value.status_code == 403

    monkeypatch.setattr(google_docs_tool, "get_session_owner", lambda session_id: "user-b", raising=False)
    with pytest.raises(google_docs_tool.HTTPException) as foreign:
        google_docs_tool._assert_session_owner("foreign-session", user)
    assert foreign.value.status_code == 403


def test_google_docs_session_owner_check_allows_owner_and_guest_mode(monkeypatch):
    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", True)
    monkeypatch.setattr(google_docs_tool, "get_session_owner", lambda session_id: "user-a", raising=False)
    user = type("User", (), {"id": "user-a"})()
    google_docs_tool._assert_session_owner("owned-session", user)

    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", False)
    google_docs_tool._assert_session_owner("guest-session", None)


@pytest.mark.asyncio
async def test_google_docs_tool_dispatch_rejects_unowned_session(monkeypatch):
    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", True)
    monkeypatch.setattr(google_docs_tool, "get_session_owner", lambda session_id: None, raising=False)
    result = await google_docs_tool.dispatch(
        "google_docs_read", {"document_id": "doc-id"}, session_id="missing-session"
    )
    assert "faqat autentifikatsiyadan" in result["error"]



@pytest.mark.asyncio
async def test_google_docs_oauth_callback_rejects_changed_session_owner_before_exchange(
    monkeypatch,
):
    import json
    from fastapi import HTTPException

    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", True)
    monkeypatch.setattr(
        google_docs_tool, "get_session_owner", lambda session_id: "another-user", raising=False
    )
    state = "owner-mismatch-state"
    google_docs_tool.ephemeral_state.put(
        f"google:docs-state:{state}",
        json.dumps({"session_id": "owned-session", "user_id": "original-user"}),
        600,
    )

    class UnexpectedHttpClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("Token exchange must not run for a changed owner")

    monkeypatch.setattr(google_docs_tool.httpx, "AsyncClient", UnexpectedHttpClient)
    with pytest.raises(HTTPException) as exc:
        await google_docs_tool.google_docs_callback(code="authorization-code", state=state)
    assert exc.value.status_code == 403
    assert google_docs_tool.ephemeral_state.get(f"google:docs-state:{state}") is None


@pytest.mark.asyncio
async def test_google_docs_oauth_callback_exchanges_code_and_persists_tokens(
    isolated_google_docs_db, monkeypatch
):
    import json

    session_id = "oauth-owner-session"
    state = "valid-oauth-state"
    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", True)
    monkeypatch.setattr(
        google_docs_tool, "get_session_owner", lambda value: "owner-123", raising=False
    )
    monkeypatch.setattr(google_docs_tool, "GOOGLE_CLIENT_ID", "client-id")
    monkeypatch.setattr(google_docs_tool, "GOOGLE_CLIENT_SECRET", "client-secret")
    monkeypatch.setattr(
        google_docs_tool, "GOOGLE_DOCS_REDIRECT_URI", "https://api.example.test/google-docs/callback"
    )
    monkeypatch.setattr(
        google_docs_tool, "FRONTEND_DOCS_SUCCESS_URL", "https://app.example.test/settings.html"
    )
    google_docs_tool.ephemeral_state.put(
        f"google:docs-state:{state}",
        json.dumps({"session_id": session_id, "user_id": "owner-123"}),
        600,
    )

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {
                "access_token": "oauth-access-secret",
                "refresh_token": "oauth-refresh-secret",
                "expires_in": 3600,
            }

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, data):
            self.calls.append((url, data))
            assert url == google_docs_tool.GOOGLE_TOKEN_URL
            assert data["code"] == "authorization-code"
            assert data["client_id"] == "client-id"
            assert data["client_secret"] == "client-secret"
            assert data["redirect_uri"] == "https://api.example.test/google-docs/callback"
            assert data["grant_type"] == "authorization_code"
            return FakeResponse()

    monkeypatch.setattr(google_docs_tool.httpx, "AsyncClient", FakeAsyncClient)
    response = await google_docs_tool.google_docs_callback(
        code="authorization-code", state=state
    )

    assert response.headers["location"] == "https://app.example.test/settings.html?google_docs=connected"
    assert google_docs_tool.ephemeral_state.get(f"google:docs-state:{state}") is None
    stored = google_docs_tool._load_credential(session_id)
    assert stored is not None
    assert google_docs_tool._decrypt_access_token(stored) == "oauth-access-secret"
    assert google_docs_tool._decrypt_refresh_token(stored) == "oauth-refresh-secret"
    assert "oauth-access-secret" not in stored.encrypted_access_token
    assert "oauth-refresh-secret" not in stored.encrypted_refresh_token


@pytest.mark.asyncio
async def test_google_docs_refresh_flow_updates_access_token_and_keeps_refresh_token(
    isolated_google_docs_db, monkeypatch
):
    session_id = "refresh-flow-session"
    google_docs_tool._persist_tokens(
        session_id,
        "expired-access-token",
        datetime.datetime.utcnow() - datetime.timedelta(minutes=1),
        "long-lived-refresh-token",
    )

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"access_token": "rotated-access-token", "expires_in": 1800}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, data):
            assert url == google_docs_tool.GOOGLE_TOKEN_URL
            assert data["grant_type"] == "refresh_token"
            assert data["refresh_token"] == "long-lived-refresh-token"
            return FakeResponse()

    monkeypatch.setattr(google_docs_tool.httpx, "AsyncClient", FakeAsyncClient)
    row = google_docs_tool._load_credential(session_id)
    token = await google_docs_tool._refresh_access_token(session_id, row)

    assert token == "rotated-access-token"
    updated = google_docs_tool._load_credential(session_id)
    assert google_docs_tool._decrypt_access_token(updated) == "rotated-access-token"
    assert google_docs_tool._decrypt_refresh_token(updated) == "long-lived-refresh-token"


@pytest.mark.asyncio
async def test_google_docs_refresh_failure_does_not_replace_stored_tokens(
    isolated_google_docs_db, monkeypatch
):
    session_id = "refresh-failure-session"
    expires_at = datetime.datetime.utcnow() - datetime.timedelta(minutes=1)
    google_docs_tool._persist_tokens(
        session_id, "old-access-token", expires_at, "stable-refresh-token"
    )

    class FailedResponse:
        status_code = 400

        @staticmethod
        def json():
            return {"error": "invalid_grant"}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, data):
            return FailedResponse()

    monkeypatch.setattr(google_docs_tool.httpx, "AsyncClient", FakeAsyncClient)
    row = google_docs_tool._load_credential(session_id)
    token = await google_docs_tool._refresh_access_token(session_id, row)

    assert token is None
    unchanged = google_docs_tool._load_credential(session_id)
    assert google_docs_tool._decrypt_access_token(unchanged) == "old-access-token"
    assert google_docs_tool._decrypt_refresh_token(unchanged) == "stable-refresh-token"


@pytest.mark.asyncio
async def test_google_docs_read_rejects_invalid_document_id_before_token_lookup(monkeypatch):
    async def unexpected_token_lookup(session_id):
        raise AssertionError("Invalid document IDs must be rejected before token lookup")

    monkeypatch.setattr(google_docs_tool, "_get_access_token", unexpected_token_lookup)
    result = await google_docs_tool.google_docs_read("session", "../not-a-document")
    assert "document_id" in result["error"]


@pytest.mark.asyncio
async def test_google_docs_dispatch_applies_session_rate_limit(monkeypatch):
    def limited(client_key):
        assert client_key == "google-docs:rate-limited-session"
        raise google_docs_tool.RateLimitExceeded("rate limit reached")

    monkeypatch.setattr(google_docs_tool, "ENABLE_AUTH", False)
    monkeypatch.setattr(google_docs_tool, "check_rate_limit", limited)
    result = await google_docs_tool.dispatch(
        "google_docs_create", {"title": "x", "content": ""}, "rate-limited-session"
    )
    assert result["error"] == "rate limit reached"


@pytest.mark.asyncio
async def test_parallel_google_docs_refresh_is_serialized(
    isolated_google_docs_db, monkeypatch
):
    import asyncio

    session_id = "parallel-refresh-session"
    google_docs_tool._persist_tokens(
        session_id,
        "expired-access-token",
        datetime.datetime.utcnow() - datetime.timedelta(minutes=1),
        "stable-refresh-token",
    )
    calls = {"count": 0}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"access_token": "single-rotated-access-token", "expires_in": 1800}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, data):
            calls["count"] += 1
            await asyncio.sleep(0.02)
            return FakeResponse()

    monkeypatch.setattr(google_docs_tool.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(google_docs_tool.rate_limiter, "REDIS_URL", "")

    tokens = await asyncio.gather(
        google_docs_tool._get_access_token(session_id),
        google_docs_tool._get_access_token(session_id),
    )

    assert tokens == ["single-rotated-access-token", "single-rotated-access-token"]
    assert calls["count"] == 1
