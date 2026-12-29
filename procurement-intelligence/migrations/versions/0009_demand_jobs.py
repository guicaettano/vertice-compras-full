"""Fila persistente de análises da integração hospedada."""
import sqlalchemy as sa
from alembic import context, op

from migrations.downgrade_plan import selected_downgrades

revision = "0009_demand_jobs"
down_revision = "0008_daily_purchase_lists"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "demand_jobs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("loja_id", sa.String(40), nullable=False),
        sa.Column("autor", sa.String(150), nullable=False),
        sa.Column("chave", sa.String(64), nullable=False, unique=True),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("parametros", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("resultado", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("erro", sa.Text(), nullable=True),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease", sa.String(32), nullable=True),
        sa.Column("lease_ate", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_demand_jobs_status", "demand_jobs", ["status"])
    op.create_index("ix_demand_jobs_store_actor_created", "demand_jobs", ["loja_id", "autor", "criado_em"])


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("O downgrade 0009 exige conexão para conferir as análises de demanda.")
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("UPDATE alembic_version SET version_num = version_num")
    else:
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(287316)")
    if connection.scalar(sa.text("SELECT 1 FROM demand_jobs LIMIT 1")):
        raise RuntimeError("Downgrade 0009 bloqueado. Há solicitações de análise de demanda.")
    # Valida os bloqueios históricos antes do primeiro DDL de um downgrade encadeado.
    reverting = selected_downgrades()
    if "0005" in reverting and any(
        connection.scalar(sa.text(statement)) for statement in (
            "SELECT 1 FROM quotation_rounds LIMIT 1",
            "SELECT 1 FROM quotation_round_suppliers LIMIT 1",
            "SELECT 1 FROM quotation_round_files LIMIT 1",
            "SELECT 1 FROM replenishment_events WHERE origem = 'agente' LIMIT 1",
        )
    ):
        raise RuntimeError("Downgrade 0005 bloqueado. Há evidências de rodadas.")
    if "0006_purchase_cycles" in reverting and any(
        connection.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1"))
        for table in ("agent_runs", "cycle_exports", "cycle_sources", "cycle_revisions", "purchase_cycles")
    ):
        raise RuntimeError("Downgrade 0006 bloqueado. Há evidências de ciclos ou execuções.")
    if "0007_agents_memory_policies" in reverting and any(
        connection.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1"))
        for table in ("agent_execution_events", "agent_executions", "purchase_memories",
                      "supplier_memories", "agent_product_links", "policy_versions")
    ):
        raise RuntimeError("Downgrade 0007 bloqueado. Há políticas, memória ou evidências de agentes.")
    if down_revision in reverting and connection.scalar(
        sa.text("SELECT 1 FROM daily_purchase_lists LIMIT 1")
    ):
        raise RuntimeError("Downgrade 0008 bloqueado. Há listas de pedidos ativas.")
    op.drop_index("ix_demand_jobs_store_actor_created", table_name="demand_jobs")
    op.drop_index("ix_demand_jobs_status", table_name="demand_jobs")
    op.drop_table("demand_jobs")
