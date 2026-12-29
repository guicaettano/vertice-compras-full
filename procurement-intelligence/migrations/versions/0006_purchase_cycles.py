"""Ciclos locais com evidências, revisões, exportações e tarefas."""
import sqlalchemy as sa
from alembic import context, op

revision = "0006_purchase_cycles"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "purchase_cycles",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("loja_id", sa.String(40), nullable=False),
        sa.Column("chave", sa.String(64), nullable=False, unique=True),
        sa.Column("resumo", sa.String(64), nullable=False),
        sa.Column("leitura", sa.JSON(), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("reposicao_id", sa.String(32), sa.ForeignKey("replenishments.id"), unique=True),
        sa.Column("rodada_id", sa.String(32), sa.ForeignKey("quotation_rounds.id"), unique=True),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_purchase_cycles_loja_id", "purchase_cycles", ["loja_id"])
    op.create_table(
        "cycle_revisions",
        sa.Column("ciclo_id", sa.String(32), sa.ForeignKey("purchase_cycles.id"), primary_key=True),
        sa.Column("versao", sa.Integer(), primary_key=True),
        sa.Column("autor", sa.String(150), nullable=False),
        sa.Column("etapa", sa.String(60), nullable=False),
        sa.Column("motivo", sa.Text()),
        sa.Column("estado", sa.JSON(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "cycle_sources",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("rodada_id", sa.String(32), nullable=False),
        sa.Column("cnpj", sa.String(14), nullable=False),
        sa.Column("arquivo", sa.String(255), nullable=False),
        sa.Column("resumo", sa.String(64), nullable=False),
        sa.Column("canal", sa.String(12), nullable=False),
        sa.Column("evidencia", sa.JSON(), nullable=False),
        sa.Column("conteudo", sa.LargeBinary(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["rodada_id", "cnpj"],
                                ["quotation_round_suppliers.rodada_id", "quotation_round_suppliers.fornecedor_cnpj"]),
        sa.UniqueConstraint("rodada_id", "cnpj", "resumo"),
    )
    op.create_table(
        "cycle_exports",
        sa.Column("proposta_id", sa.String(32), sa.ForeignKey("replenishment_events.id"), primary_key=True),
        sa.Column("destino", sa.String(24), primary_key=True),
        sa.Column("aprovacao_id", sa.String(32), sa.ForeignKey("replenishment_events.id"), nullable=False),
        sa.Column("resumo", sa.String(64), nullable=False),
        sa.Column("conteudo", sa.LargeBinary(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "agent_runs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("store", sa.String(50), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("lease", sa.Float(), nullable=False),
        sa.Column("updated", sa.Float(), nullable=False),
        sa.Column("result", sa.JSON()),
    )


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("O downgrade 0006 exige conexão para conferir o histórico de compras.")
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("UPDATE alembic_version SET version_num = version_num")
    else:
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(287316)")
    tables = ("agent_runs", "cycle_exports", "cycle_sources", "cycle_revisions", "purchase_cycles")
    if any(connection.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1")) for table in tables):
        raise RuntimeError("Downgrade 0006 bloqueado. Há evidências de ciclos ou execuções.")
    # Antecipar a proteção de 0005 quando o destino também removeria rodadas.
    if context.get_revision_argument() in ("0004", "0003", "0002", "0001", "base", None) and (
        connection.scalar(sa.text("SELECT 1 FROM quotation_rounds LIMIT 1"))
        or connection.scalar(sa.text("SELECT 1 FROM replenishment_events WHERE origem = 'agente' LIMIT 1"))
    ):
        raise RuntimeError("Downgrade 0005 bloqueado. Há evidências de rodadas.")
    for table in tables:
        op.drop_table(table)
