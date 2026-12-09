import sqlite3

from alembic.config import Config
from alembic import command


def _config():
    return Config("alembic.ini")


def test_fresh_database_upgrade_and_downgrade_are_safe(tmp_path, monkeypatch):
    db_path = tmp_path / "fresh.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")

    command.upgrade(_config(), "head")
    command.check(_config())

    connection = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "users" in tables
        assert "sessions" in tables
        assert "messages" in tables
        assert "prompt_templates" in tables
        assert "workspace_agents" in tables
        assert "vector_spaces" in tables
        assert "alembic_version" in tables
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()[0] == "0003_vector_space_registry"
    finally:
        connection.close()

    # The baseline deliberately refuses destructive downgrade.
    try:
        command.downgrade(_config(), "base")
    except RuntimeError as exc:
        assert "Refusing destructive downgrade" in str(exc)
    else:
        raise AssertionError("initial migration downgrade must be blocked")


def test_initial_revision_refuses_existing_unversioned_database(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(db_path)
    connection.execute("CREATE TABLE users (id VARCHAR PRIMARY KEY, email VARCHAR)")
    connection.execute(
        "INSERT INTO users (id, email) VALUES ('existing-user', 'kept@example.test')"
    )
    connection.commit()
    connection.close()

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")

    try:
        command.upgrade(_config(), "head")
    except RuntimeError as exc:
        assert "existing unversioned database" in str(exc)
    else:
        raise AssertionError("legacy database must not be stamped or altered")

    connection = sqlite3.connect(db_path)
    try:
        assert connection.execute(
            "SELECT email FROM users WHERE id='existing-user'"
        ).fetchone()[0] == "kept@example.test"
        # Alembic creates its bookkeeping table before calling the revision;
        # the failed revision must leave it empty so no false baseline is recorded.
        version_row = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()
        assert version_row is None
    finally:
        connection.close()
