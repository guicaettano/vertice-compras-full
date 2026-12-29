"""Sessões transacionais e conexão SQLite ou PostgreSQL."""
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings


class Database:
    def __init__(self, settings: Settings) -> None:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(settings.db_url, pool_pre_ping=True)
        self.sqlite = self.engine.dialect.name == "sqlite"
        if self.sqlite:
            def foreign_keys(connection: Any, _: Any) -> None:
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA busy_timeout=10000")
                cursor.close()

            event.listen(self.engine, "connect", foreign_keys)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def transaction(self, write: bool = False) -> Iterator[Session]:
        """Serializa alterações de catálogo para manter vínculos consistentes."""
        with self.sessions.begin() as session:
            if write:
                session.execute(text("BEGIN IMMEDIATE" if self.sqlite else "SELECT pg_advisory_xact_lock(287316)"))
            yield session

