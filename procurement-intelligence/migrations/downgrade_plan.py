"""Resolve a seleção de revisões uma vez por execução de downgrade."""
from alembic import context


def selected_downgrades() -> frozenset[str]:
    migration = context.get_context()
    key = "procurement_downgrade_plan"
    if key not in migration.opts:
        scripts = migration.script
        assert scripts is not None
        # O destino relativo deve partir da mesma revisão mesmo após um passo alterar alembic_version.
        migration.opts[key] = frozenset(
            step.revision for step in scripts.iterate_revisions(
                migration.get_current_heads(), context.get_revision_argument(), select_for_downgrade=True,
            )
        )
    return migration.opts[key]
