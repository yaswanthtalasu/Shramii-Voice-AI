"""Integration test fixtures for real PostgreSQL and MongoDB instances."""

from __future__ import annotations

import os
from collections.abc import Generator

import pytest
from dotenv import load_dotenv
from pymongo.database import Database
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.config import PROJECT_ROOT
from app.database.mongodb import (
    check_mongo_connection,
    create_mongo_client,
    ensure_mongo_indexes,
    get_mongo_database,
)
from app.database.postgres import (
    Base,
    check_postgres_connection,
    create_postgres_engine,
    create_session_factory,
)

load_dotenv(PROJECT_ROOT / ".env", override=False)


@pytest.fixture(scope="session")
def pg_session_factory() -> Generator[sessionmaker[Session], None, None]:
    """Provide a real PostgreSQL session factory, or skip if unavailable."""
    db_url = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL", "").strip()
    if not db_url:
        pytest.skip(
            "PostgreSQL integration tests skipped: DATABASE_URL / TEST_DATABASE_URL is not set."
        )

    ok, msg = check_postgres_connection(db_url)
    if not ok:
        pytest.skip(f"PostgreSQL integration tests skipped: {msg}")

    engine = create_postgres_engine(db_url)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture()
def pg_session(
    pg_session_factory: sessionmaker[Session],
) -> Generator[Session, None, None]:
    """Clean PostgreSQL tables before each test and provide a session."""
    session = pg_session_factory()
    try:
        session.execute(
            text(
                "TRUNCATE TABLE final_schedule, call_responses, waiting_list, "
                "visits, technicians, customers CASCADE"
            )
        )
        session.commit()
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture(scope="session")
def mongo_db() -> Generator[Database, None, None]:
    """Provide a real MongoDB test database, or skip if unavailable."""
    uri = os.getenv("MONGODB_URI", "").strip() or "mongodb://localhost:27017"
    db_name = os.getenv("TEST_MONGODB_DATABASE", "").strip() or "shramii_voice_ai_test"

    ok, msg = check_postgres_or_mongo_msg(uri, db_name)
    if not ok:
        pytest.skip(f"MongoDB integration tests skipped: {msg}")

    client = create_mongo_client(uri)
    db = get_mongo_database(client, db_name)
    ensure_mongo_indexes(db)
    try:
        yield db
    finally:
        client.drop_database(db_name)
        client.close()


def check_postgres_or_mongo_msg(uri: str, db_name: str) -> tuple[bool, str]:
    return check_mongo_connection(uri, db_name)
