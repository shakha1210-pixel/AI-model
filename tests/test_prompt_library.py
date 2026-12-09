import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database


@pytest.fixture
def prompt_db(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    database.Base.metadata.create_all(bind=engine)
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(database, "SessionLocal", testing_session)
    with testing_session() as db:
        db.add_all([
            database.User(id="prompt-user-1", email="p1@example.test"),
            database.User(id="prompt-user-2", email="p2@example.test"),
        ])
        db.commit()
    yield


def test_prompt_crud_and_favorites_are_user_scoped(prompt_db):
    created = database.create_prompt("prompt-user-1", "Explain simply", "Explain this topic simply.", "Study")
    assert created["title"] == "Explain simply"
    assert created["is_favorite"] is False

    updated = database.update_prompt(
        "prompt-user-1", created["id"], {"is_favorite": True, "category": "Learning"}
    )
    assert updated["is_favorite"] is True
    assert updated["category"] == "Learning"
    assert len(database.list_prompts("prompt-user-1")) == 1
    assert database.list_prompts("prompt-user-2") == []

    assert database.delete_prompt("prompt-user-1", created["id"]) is True
    assert database.list_prompts("prompt-user-1") == []


def test_prompt_cannot_be_read_or_updated_by_another_user(prompt_db):
    created = database.create_prompt("prompt-user-1", "Private", "Private prompt")
    with pytest.raises(LookupError):
        database.update_prompt("prompt-user-2", created["id"], {"title": "stolen"})
    assert database.delete_prompt("prompt-user-2", created["id"]) is False


def test_prompt_update_rejects_empty_and_unknown_changes(prompt_db):
    created = database.create_prompt("prompt-user-1", "Valid", "Valid prompt")
    with pytest.raises(ValueError):
        database.update_prompt("prompt-user-1", created["id"], {})
    with pytest.raises(ValueError):
        database.update_prompt("prompt-user-1", created["id"], {"user_id": "prompt-user-2"})
