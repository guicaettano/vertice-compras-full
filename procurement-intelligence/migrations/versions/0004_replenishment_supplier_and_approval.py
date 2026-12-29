"""Identidades operacionais de fornecedores e dados de aprovação."""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("replenishment_events", sa.Column("aprovacao", sa.JSON()))
    op.create_table(
        "replenishment_suppliers",
        sa.Column("cnpj", sa.String(14), primary_key=True),
        sa.Column("nome", sa.String(150), nullable=False),
    )
    op.create_table(
        "replenishment_source_suppliers",
        sa.Column("fonte_id", sa.String(32), sa.ForeignKey("replenishment_sources.id"), primary_key=True),
        sa.Column("fornecedor_cnpj", sa.String(14), sa.ForeignKey("replenishment_suppliers.cnpj"), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("replenishment_source_suppliers")
    op.drop_table("replenishment_suppliers")
    op.drop_column("replenishment_events", "aprovacao")
