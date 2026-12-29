"""Async SQLAlchemy engine and session factory helpers."""
from __future__ import annotations

import os
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from .models import Base


def get_database_url() -> str:
    """Return `PHARMA_AD_DATABASE_URL` or `DATABASE_URL` from the environment or fail loudly."""
    url = (
        os.environ.get("PHARMA_AD_DATABASE_URL", "").strip()
        or os.environ.get("DATABASE_URL", "").strip()
    )
    if not url:
        raise RuntimeError(
            "PHARMA_AD_DATABASE_URL or DATABASE_URL environment variable must be set"
        )
    return url


def _enable_sqlite_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_db_engine(url: str | None = None, *, echo: bool = False) -> AsyncEngine:
    """Create an `AsyncEngine` for PostgreSQL (`asyncpg`) or SQLite (`aiosqlite`)."""
    resolved_url = get_database_url() if url is None else url
    engine = create_async_engine(resolved_url, echo=echo, pool_pre_ping=True)
    if resolved_url.startswith("sqlite"):
        event.listen(engine.sync_engine, "connect", _enable_sqlite_foreign_keys)
    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create an async session factory with `expire_on_commit=False`."""
    return async_sessionmaker(engine, expire_on_commit=False)


async def init_schema(engine: AsyncEngine) -> None:
    """Create all ORM tables directly (intended for hermetic SQLite unit tests)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
