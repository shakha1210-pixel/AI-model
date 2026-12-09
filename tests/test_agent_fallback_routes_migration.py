from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from database import Agent, Base


def test_agent_fallback_routes_metadata_and_migration(tmp_path, monkeypatch):
    db_path = tmp_path / "fallback-routes.sqlite"
    url = f"sqlite:///{db_path}"
    engine = create_engine(url)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)

    command.upgrade(config, "0001_initial_schema")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, email, email_verified) "
                "VALUES ('u1', 'u1@example.test', 1)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO provider_connections "
                "(id, user_id, provider_id, display_name, encrypted_api_key, "
                "encryption_key_version, created_at, updated_at) "
                "VALUES ('c1', 'u1', 'openai', 'primary', 'cipher', 'v1', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO workspace_agents "
                "(id, user_id, provider_connection_id, name, description, system_prompt, "
                "model_id, temperature, max_tokens, permissions, is_active, created_at, updated_at) "
                "VALUES ('a1', 'u1', 'c1', 'agent', '', 'system', 'gpt-test', 0.7, 100, '[]', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )

    command.upgrade(config, "head")
    columns = {column["name"] for column in inspect(engine).get_columns("workspace_agents")}
    assert "fallback_routes" in columns
    with Session(engine) as session:
        agent = session.query(Agent).filter_by(id="a1").one()
        assert agent.fallback_routes == []
        agent.fallback_routes = [{"connection_id": "c2", "model_id": "claude-test"}]
        session.commit()
        session.expire_all()
        assert session.query(Agent).filter_by(id="a1").one().fallback_routes == [
            {"connection_id": "c2", "model_id": "claude-test"}
        ]
    engine.dispose()
