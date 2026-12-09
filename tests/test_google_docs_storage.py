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
