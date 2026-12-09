"""Add explicitly configured per-agent provider fallback routes."""
from alembic import op
import sqlalchemy as sa

revision = "0002_agent_fallback_routes"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workspace_agents",
        sa.Column(
            "fallback_routes",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )


def downgrade() -> None:
    # Keep user configuration safe: rollback must be an explicit reviewed action.
    raise RuntimeError(
        "Refusing destructive downgrade: workspace_agents.fallback_routes may "
        "contain user routing configuration. Use a reviewed forward migration."
    )
