"""Track asymmetric embedding input type in vector-space identity."""
from alembic import op
import sqlalchemy as sa

revision = "0004_embedding_input_type"
down_revision = "0003_vector_space_registry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("vector_spaces") as batch:
        batch.add_column(
            sa.Column("input_type", sa.String(16), nullable=False, server_default="DEFAULT")
        )
        batch.drop_constraint("uq_vector_space_identity", type_="unique")
        batch.create_unique_constraint(
            "uq_vector_space_identity",
            ["user_id", "provider_connection_id", "model_id", "dimensions", "task_type", "input_type"],
        )


def downgrade() -> None:
    raise RuntimeError(
        "Refusing destructive downgrade: asymmetric vector-space metadata may "
        "be required to distinguish query and passage vectors."
    )
