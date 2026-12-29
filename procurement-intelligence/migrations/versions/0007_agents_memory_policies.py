"""Tabelas aditivas para políticas versionadas, memória compartilhada e execuções de agentes IA."""
import sqlalchemy as sa
from alembic import context, op

from migrations.downgrade_plan import selected_downgrades

revision = "0007_agents_memory_policies"
down_revision = "0006_purchase_cycles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "policy_versions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("loja_id", sa.String(40), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("estado", sa.String(20), nullable=False),
        sa.Column("parametros", sa.JSON(), nullable=False),
        sa.Column("instrucao_origem", sa.Text()),
        sa.Column("autor", sa.String(150), nullable=False),
        sa.Column("aprovador", sa.String(150)),
        sa.Column("resumo_sha256", sa.String(64), nullable=False),
        sa.Column("vigente", sa.Boolean(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("publicado_em", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("loja_id", "versao"),
    )
    op.create_index("ix_policy_versions_loja_id", "policy_versions", ["loja_id"])
    op.create_index("ix_policy_versions_estado", "policy_versions", ["estado"])

    op.create_table(
        "agent_product_links",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("loja_id", sa.String(40), nullable=False),
        sa.Column("sku_interno", sa.String(120), nullable=False),
        sa.Column("fornecedor_cnpj", sa.String(14)),
        sa.Column("codigo_externo", sa.String(120)),
        sa.Column("marca", sa.String(150)),
        sa.Column("referencia", sa.String(150)),
        sa.Column("aplicacao", sa.Text()),
        sa.Column("unidade", sa.String(40)),
        sa.Column("embalagem", sa.Integer()),
        sa.Column("tipo_relacao", sa.String(32), nullable=False),
        sa.Column("escopo", sa.String(32), nullable=False),
        sa.Column("ciclo_id", sa.String(32)),
        sa.Column("evidencias", sa.JSON(), nullable=False),
        sa.Column("decisao_humana", sa.String(40)),
        sa.Column("motivo_rejeicao", sa.Text()),
        sa.Column("autor", sa.String(150), nullable=False),
        sa.Column("origem", sa.String(120), nullable=False),
        sa.Column("validade_ate", sa.DateTime(timezone=True)),
        sa.Column("revogado_em", sa.DateTime(timezone=True)),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_product_links_loja_id", "agent_product_links", ["loja_id"])
    op.create_index("ix_agent_product_links_sku_interno", "agent_product_links", ["sku_interno"])
    op.create_index("ix_agent_product_links_fornecedor_cnpj", "agent_product_links", ["fornecedor_cnpj"])
    op.create_index("ix_agent_product_links_ciclo_id", "agent_product_links", ["ciclo_id"])

    op.create_table(
        "supplier_memories",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("loja_id", sa.String(40), nullable=False),
        sa.Column("fornecedor_cnpj", sa.String(14), nullable=False),
        sa.Column("fornecedor_nome", sa.String(150), nullable=False),
        sa.Column("categorias", sa.JSON(), nullable=False),
        sa.Column("condicoes_comerciais", sa.JSON(), nullable=False),
        sa.Column("minimo_centavos", sa.Integer()),
        sa.Column("prazo_medio_dias", sa.Integer()),
        sa.Column("condicao_frete", sa.String(120)),
        sa.Column("historico_respostas", sa.JSON(), nullable=False),
        sa.Column("desempenho", sa.JSON(), nullable=False),
        sa.Column("origem", sa.String(120), nullable=False),
        sa.Column("escopo", sa.String(32), nullable=False),
        sa.Column("validade_ate", sa.DateTime(timezone=True)),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("loja_id", "fornecedor_cnpj"),
    )
    op.create_index("ix_supplier_memories_loja_id", "supplier_memories", ["loja_id"])
    op.create_index("ix_supplier_memories_fornecedor_cnpj", "supplier_memories", ["fornecedor_cnpj"])

    op.create_table(
        "purchase_memories",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("loja_id", sa.String(40), nullable=False),
        sa.Column("ciclo_id", sa.String(32)),
        sa.Column("sku_interno", sa.String(120), nullable=False),
        sa.Column("fornecedor_cnpj", sa.String(14)),
        sa.Column("tipo_registro", sa.String(32), nullable=False),
        sa.Column("quantidade", sa.Integer()),
        sa.Column("valor_unitario_centavos", sa.Integer()),
        sa.Column("valor_total_centavos", sa.Integer()),
        sa.Column("unidade", sa.String(40)),
        sa.Column("decisao_comprador", sa.String(80)),
        sa.Column("motivo_rejeicao", sa.Text()),
        sa.Column("detalhes", sa.JSON(), nullable=False),
        sa.Column("origem", sa.String(120), nullable=False),
        sa.Column("escopo", sa.String(32), nullable=False),
        sa.Column("validade_ate", sa.DateTime(timezone=True)),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_purchase_memories_loja_id", "purchase_memories", ["loja_id"])
    op.create_index("ix_purchase_memories_ciclo_id", "purchase_memories", ["ciclo_id"])
    op.create_index("ix_purchase_memories_sku_interno", "purchase_memories", ["sku_interno"])
    op.create_index("ix_purchase_memories_fornecedor_cnpj", "purchase_memories", ["fornecedor_cnpj"])
    op.create_index("ix_purchase_memories_tipo_registro", "purchase_memories", ["tipo_registro"])

    op.create_table(
        "agent_executions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("chave_idempotencia", sa.String(128), unique=True),
        sa.Column("loja_id", sa.String(40), nullable=False),
        sa.Column("ciclo_id", sa.String(32)),
        sa.Column("agente_id", sa.String(40), nullable=False),
        sa.Column("objetivo", sa.Text(), nullable=False),
        sa.Column("estado", sa.String(32), nullable=False),
        sa.Column("modo_provedor", sa.String(32), nullable=False),
        sa.Column("modelo", sa.String(120)),
        sa.Column("etapa_atual", sa.String(120)),
        sa.Column("parametros", sa.JSON(), nullable=False),
        sa.Column("ferramentas_executadas", sa.JSON(), nullable=False),
        sa.Column("evidencias_consultadas", sa.JSON(), nullable=False),
        sa.Column("resultado", sa.JSON()),
        sa.Column("pendencias", sa.JSON(), nullable=False),
        sa.Column("motivo_interrupcao", sa.Text()),
        sa.Column("estado_retomada", sa.JSON()),
        sa.Column("chamadas_modelo", sa.Integer(), nullable=False),
        sa.Column("chamadas_ferramentas", sa.Integer(), nullable=False),
        sa.Column("tokens_consumidos", sa.Integer(), nullable=False),
        sa.Column("custo_estimado_centavos", sa.Integer(), nullable=False),
        sa.Column("duracao_ms", sa.Integer(), nullable=False),
        sa.Column("tentativas_recuperacao", sa.Integer(), nullable=False),
        sa.Column("cancelada", sa.Boolean(), nullable=False),
        sa.Column("autor", sa.String(150), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("concluido_em", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_agent_executions_loja_id", "agent_executions", ["loja_id"])
    op.create_index("ix_agent_executions_ciclo_id", "agent_executions", ["ciclo_id"])
    op.create_index("ix_agent_executions_agente_id", "agent_executions", ["agente_id"])
    op.create_index("ix_agent_executions_estado", "agent_executions", ["estado"])

    op.create_table(
        "agent_execution_events",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("execucao_id", sa.String(32), sa.ForeignKey("agent_executions.id"), nullable=False),
        sa.Column("sequencia", sa.Integer(), nullable=False),
        sa.Column("tipo", sa.String(40), nullable=False),
        sa.Column("agente", sa.String(40), nullable=False),
        sa.Column("mensagem", sa.Text(), nullable=False),
        sa.Column("dados", sa.JSON(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("execucao_id", "sequencia"),
    )
    op.create_index("ix_agent_execution_events_execucao_id", "agent_execution_events", ["execucao_id"])


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("O downgrade 0007 exige conexão para conferir dados persistidos.")
    connection = op.get_bind()
    if connection.dialect.name == "sqlite":
        connection.exec_driver_sql("UPDATE alembic_version SET version_num = version_num")
    else:
        connection.exec_driver_sql("SELECT pg_advisory_xact_lock(287316)")
    tables = (
        "agent_execution_events",
        "agent_executions",
        "purchase_memories",
        "supplier_memories",
        "agent_product_links",
        "policy_versions",
    )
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
    if any(connection.scalar(sa.text(f"SELECT 1 FROM {table} LIMIT 1")) for table in tables):
        raise RuntimeError("Downgrade 0007 bloqueado. Há políticas, memória ou evidências de agentes.")
    for table in tables:
        op.drop_table(table)
