import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database


@pytest.fixture
def session_db(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    database.Base.metadata.create_all(bind=engine)
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(database, "SessionLocal", testing_session)

    with testing_session() as db:
        user = database.User(id="user-1", email="one@example.test")
        other = database.User(id="user-2", email="two@example.test")
        db.add_all([user, other])
        db.flush()
        db.add(database.ChatSession(id="session-1", user_id=user.id))
        db.add(database.ChatSession(id="session-2", user_id=other.id))
        db.add(database.ChatMessage(
            session_id="session-1", role="user", content="First useful question"
        ))
        db.commit()

    yield


def test_session_preferences_rename_pin_and_archive(session_db):
    updated = database.update_session_preferences(
        "session-1",
        "user-1",
        {"title": "My saved title", "is_pinned": True},
    )

    assert updated == {
        "session_id": "session-1",
        "title": "My saved title",
        "is_pinned": True,
        "is_archived": False,
    }
    active = database.list_sessions(user_id="user-1")
    assert len(active) == 1
    assert active[0]["title"] == "My saved title"
    assert active[0]["is_pinned"] is True

    database.update_session_preferences(
        "session-1", "user-1", {"is_archived": True}
    )
    assert database.list_sessions(user_id="user-1") == []
    archived = database.list_sessions(user_id="user-1", include_archived=True)
    assert len(archived) == 1
    assert archived[0]["is_archived"] is True


def test_session_preferences_enforce_owner(session_db):
    with pytest.raises(PermissionError):
        database.update_session_preferences(
            "session-1", "user-2", {"title": "not yours"}
        )


def test_session_preferences_reject_unknown_or_empty_updates(session_db):
    with pytest.raises(ValueError):
        database.update_session_preferences("session-1", "user-1", {})
    with pytest.raises(ValueError):
        database.update_session_preferences(
            "session-1", "user-1", {"user_id": "user-2"}
        )
