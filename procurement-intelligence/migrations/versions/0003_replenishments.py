"""Solicitações de reposição, histórico de decisões e PDFs de origem."""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "replenishments",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("loja", sa.String(150), nullable=False),
        sa.Column("lista", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "replenishment_events",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("reposicao_id", sa.String(32), sa.ForeignKey("replenishments.id"), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("tipo", sa.String(24), nullable=False),
        sa.Column("autor", sa.String(150), nullable=False),
        sa.Column("nota", sa.Text()),
        sa.Column("proposta_aprovada_id", sa.String(32), sa.ForeignKey("replenishment_events.id")),
        sa.Column("proposta", sa.JSON()),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("reposicao_id", "versao"),
    )
    op.create_table(
        "replenishment_sources",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("proposta_id", sa.String(32), sa.ForeignKey("replenishment_events.id"), nullable=False),
        sa.Column("fornecedor", sa.String(150), nullable=False),
        sa.Column("arquivo_pdf", sa.String(255), nullable=False),
        sa.Column("conteudo", sa.LargeBinary(), nullable=False),
    )
    op.create_index("ix_replenishment_sources_proposta_id", "replenishment_sources", ["proposta_id"])


def downgrade() -> None:
    op.drop_index("ix_replenishment_sources_proposta_id", table_name="replenishment_sources")
    op.drop_table("replenishment_sources")
    op.drop_table("replenishment_events")
    op.drop_table("replenishments")
