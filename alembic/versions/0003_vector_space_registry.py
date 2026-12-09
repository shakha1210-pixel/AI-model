"""Create tenant-scoped embedding vector-space registry."""
from alembic import op
import sqlalchemy as sa

revision = "0003_vector_space_registry"
down_revision = "0002_agent_fallback_routes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vector_spaces",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "provider_connection_id",
            sa.String(),
            sa.ForeignKey("provider_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider_id", sa.String(), nullable=False),
        sa.Column("model_id", sa.String(160), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column("task_type", sa.String(40), nullable=False, server_default="DEFAULT"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "user_id", "provider_connection_id", "model_id", "dimensions", "task_type",
            name="uq_vector_space_identity",
        ),
    )
    op.create_index("ix_vector_spaces_user_id", "vector_spaces", ["user_id"])
    op.create_index(
        "ix_vector_spaces_provider_connection_id",
        "vector_spaces",
        ["provider_connection_id"],
    )
    op.create_index("ix_vector_spaces_provider_id", "vector_spaces", ["provider_id"])


def downgrade() -> None:
    raise RuntimeError(
        "Refusing destructive downgrade: vector-space metadata may be used "
        "to validate persisted embeddings. Use a reviewed forward migration."
    )
