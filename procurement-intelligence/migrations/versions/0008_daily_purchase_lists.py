"""Lista de pedidos recorrente por loja."""
import sqlalchemy as sa
from alembic import context, op

from migrations.downgrade_plan import selected_downgrades

revision = "0008_daily_purchase_lists"
down_revision = "0007_agents_memory_policies"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "daily_purchase_lists",
        sa.Column("loja_id", sa.String(40), primary_key=True),
        sa.Column("ciclo_id", sa.String(32), sa.ForeignKey("purchase_cycles.id"), nullable=False),
        sa.Column("parametros", sa.JSON(), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("O downgrade 0008 exige conexão para conferir as listas de pedidos.")
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("UPDATE alembic_version SET version_num = version_num")
    else:
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(287316)")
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
    if down_revision in reverting and any(
        connection.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1"))
        for table in ("agent_execution_events", "agent_executions", "purchase_memories",
                      "supplier_memories", "agent_product_links", "policy_versions")
    ):
        raise RuntimeError("Downgrade 0007 bloqueado. Há políticas, memória ou evidências de agentes.")
    if connection.scalar(sa.text("SELECT 1 FROM daily_purchase_lists LIMIT 1")):
        raise RuntimeError("Downgrade 0008 bloqueado. Há listas de pedidos ativas.")
    op.drop_table("daily_purchase_lists")
