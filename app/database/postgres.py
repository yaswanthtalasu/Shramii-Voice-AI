"""PostgreSQL SQLAlchemy engine, session management, and connection helpers."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


class DatabaseConnectionError(RuntimeError):
    """Raised when PostgreSQL cannot be reached or initialized."""


def create_postgres_engine(database_url: str | None = None) -> Engine:
    """Create a configured SQLAlchemy Engine for PostgreSQL."""
    url = database_url or get_settings().database_url
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        future=True,
    )


def create_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Create a SQLAlchemy sessionmaker bound to the given or default engine."""
    target_engine = engine or create_postgres_engine()
    return sessionmaker(
        bind=target_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


@contextmanager
def get_db_session(
    session_factory: sessionmaker[Session] | None = None,
) -> Generator[Session, None, None]:
    """Provide a transactional SQLAlchemy session with automatic commit/rollback."""
    factory = session_factory or create_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def check_postgres_connection(database_url: str | None = None) -> tuple[bool, str]:
    """Verify PostgreSQL connectivity and return (ok, detail_message)."""
    engine: Engine | None = None
    try:
        engine = create_postgres_engine(database_url)
        with engine.connect() as conn:
            version = conn.execute(text("SELECT version()")).scalar_one()
        return True, f"Connected to PostgreSQL: {version}"
    except SQLAlchemyError as exc:
        return False, f"PostgreSQL connection failed: {exc}"
    except Exception as exc:
        return False, f"PostgreSQL configuration/connection error: {exc}"
    finally:
        if engine is not None:
            engine.dispose()
