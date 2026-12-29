"""Idempotent CLI script to seed PostgreSQL and MongoDB with Phase 1 mock data."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import ConfigurationError, get_settings
from app.database.mongodb import (
    create_mongo_client,
    ensure_mongo_indexes,
    get_mongo_database,
)
from app.database.postgres import create_postgres_engine, create_session_factory, get_db_session
from app.database.repositories.mongo_repo import MongoRepository
from app.database.repositories.postgres_repo import PostgresRepository
from app.services.mock_data import get_tomorrow_ist, seed_mongo_data, seed_postgres_data


def main() -> int:
    try:
        settings = get_settings()
    except ConfigurationError as exc:
        print(f"[CONFIG ERROR] {exc}")
        return 1

    tomorrow = get_tomorrow_ist()
    print(f"Seeding data for tomorrow (Asia/Kolkata): {tomorrow.isoformat()}")

    engine = create_postgres_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        with get_db_session(session_factory) as session:
            pg_repo = PostgresRepository(session)
            pg_counts = seed_postgres_data(pg_repo, target_date=tomorrow)
        print(f"[PostgreSQL] Seeded/verified: {pg_counts}")
    finally:
        engine.dispose()

    mongo_client = create_mongo_client(settings.mongodb_uri)
    try:
        mongo_db = get_mongo_database(mongo_client, settings.mongodb_database)
        ensure_mongo_indexes(mongo_db)
        mongo_repo = MongoRepository(mongo_db)
        mongo_count = seed_mongo_data(mongo_repo)
        print(f"[MongoDB]    Seeded/verified extracted_details: {mongo_count}")
    finally:
        mongo_client.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
