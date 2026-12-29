"""CLI script to verify PostgreSQL and MongoDB connectivity."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import ConfigurationError, get_settings
from app.database.mongodb import check_mongo_connection
from app.database.postgres import check_postgres_connection


def main() -> int:
    try:
        settings = get_settings()
    except ConfigurationError as exc:
        print(f"[CONFIG ERROR] {exc}")
        return 1

    pg_ok, pg_msg = check_postgres_connection(settings.database_url)
    mongo_ok, mongo_msg = check_mongo_connection(
        settings.mongodb_uri, settings.mongodb_database
    )

    print(f"[PostgreSQL] {'OK' if pg_ok else 'FAILED'} - {pg_msg}")
    print(f"[MongoDB]    {'OK' if mongo_ok else 'FAILED'} - {mongo_msg}")

    return 0 if (pg_ok and mongo_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
