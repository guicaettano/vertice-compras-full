"""Rodadas de cotação, respostas e documentos de origem."""
import sqlalchemy as sa
from alembic import context, op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("replenishment_events", sa.Column("origem", sa.String(16)))
    op.create_table(
        "quotation_rounds",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("reposicao_id", sa.String(32), sa.ForeignKey("replenishments.id"), nullable=False),
        sa.Column("prazo", sa.String(40), nullable=False),
        sa.Column("condicoes", sa.Text()),
        sa.Column("resultado", sa.String(24)),
        sa.Column("motivo_encerramento", sa.Text()),
        sa.Column("proposta_id", sa.String(32), sa.ForeignKey("replenishment_events.id"), unique=True),
        sa.Column("criada_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("encerrada_em", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_quotation_rounds_reposicao_id", "quotation_rounds", ["reposicao_id"])
    op.create_table(
        "quotation_round_suppliers",
        sa.Column("rodada_id", sa.String(32), sa.ForeignKey("quotation_rounds.id"), primary_key=True),
        sa.Column("fornecedor_cnpj", sa.String(14), sa.ForeignKey("replenishment_suppliers.cnpj"), primary_key=True),
        sa.Column("fornecedor", sa.String(150), nullable=False),
        sa.Column("enviada_em", sa.DateTime(timezone=True)),
        sa.Column("respondida_em", sa.DateTime(timezone=True)),
        sa.Column("resposta", sa.String(16)),
        sa.Column("nota", sa.Text()),
    )
    op.create_table(
        "quotation_round_files",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("rodada_id", sa.String(32), nullable=False),
        sa.Column("fornecedor_cnpj", sa.String(14), nullable=False),
        sa.Column("arquivo_pdf", sa.String(255), nullable=False),
        sa.Column("tamanho", sa.Integer(), nullable=False),
        sa.Column("linhas", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("arquivada_em", sa.DateTime(timezone=True)),
        sa.Column("evidencia", sa.JSON(), nullable=False),
        sa.Column("extracao", sa.JSON(), nullable=False),
        sa.Column("conteudo", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["rodada_id", "fornecedor_cnpj"],
            ["quotation_round_suppliers.rodada_id", "quotation_round_suppliers.fornecedor_cnpj"],
        ),
    )


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("O downgrade 0005 exige conexão para verificar se há evidências de rodadas.")
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        # O UPDATE inicia uma transação real de escrita no driver SQLite, até o final do DDL.
        connection.exec_driver_sql("UPDATE alembic_version SET version_num = version_num WHERE version_num = '0005'")
    else:
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(287316)")
    evidence = (
        "SELECT 1 FROM quotation_rounds LIMIT 1",
        "SELECT 1 FROM quotation_round_suppliers LIMIT 1",
        "SELECT 1 FROM quotation_round_files LIMIT 1",
        "SELECT 1 FROM replenishment_events WHERE origem = 'agente' LIMIT 1",
    )
    if any(connection.scalar(sa.text(statement)) for statement in evidence):
        raise RuntimeError("Downgrade 0005 bloqueado. O banco contém rodadas ou evidências do agente.")
    op.drop_table("quotation_round_files")
    op.drop_table("quotation_round_suppliers")
    op.drop_index("ix_quotation_rounds_reposicao_id", table_name="quotation_rounds")
    op.drop_table("quotation_rounds")
    op.drop_column("replenishment_events", "origem")
