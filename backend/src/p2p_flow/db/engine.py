"""SQLAlchemy engine and session management tuned for Neon Serverless Postgres."""

from __future__ import annotations

from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from p2p_flow.config import get_settings


def build_runtime_engine(database_url: str) -> Engine:
    """Create a Neon-safe pooled SQLAlchemy engine.

    `pool_pre_ping=True` is mandatory for Neon compute scale-to-zero drops.
    """
    return create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        pool_timeout=30,
        pool_recycle=1800,
    )


def build_direct_engine(database_url_unpooled: str) -> Engine:
    """Create a direct/unpooled SQLAlchemy engine for DDL or schema tasks."""
    return create_engine(
        database_url_unpooled,
        pool_pre_ping=True,
        pool_size=2,
        max_overflow=2,
    )


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL is not configured.")
    return build_runtime_engine(settings.database_url)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(autocommit=False, autoflush=False, bind=get_engine())


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
