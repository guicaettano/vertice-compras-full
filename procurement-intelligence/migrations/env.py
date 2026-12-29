"""Aplica a configuração de banco compartilhada com a API."""
from alembic import context

from app.config import Settings
from app.models.database import Database
from app.models.entities import Base
from sqlalchemy.engine import Connection


def migrate(connection: Connection) -> None:
    """Aplica as revisões na conexão fornecida."""
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=Settings.from_env().db_url, target_metadata=Base.metadata,
                      literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()
elif connection := context.config.attributes.get("connection"):
    migrate(connection)
else:
    with Database(Settings.from_env()).engine.connect() as connection:
        migrate(connection)

