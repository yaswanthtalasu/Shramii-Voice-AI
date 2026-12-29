"""MongoDB client management, index creation, and connectivity checks."""

from __future__ import annotations

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from app.config import get_settings


def create_mongo_client(
    mongodb_uri: str | None = None,
    server_selection_timeout_ms: int = 3000,
) -> MongoClient:
    """Create a configured PyMongo MongoClient."""
    uri = mongodb_uri or get_settings().mongodb_uri
    return MongoClient(uri, serverSelectionTimeoutMS=server_selection_timeout_ms)


def get_mongo_database(
    client: MongoClient | None = None,
    database_name: str | None = None,
) -> Database:
    """Return the configured MongoDB Database instance."""
    settings = get_settings() if (client is None or database_name is None) else None
    target_client = client or create_mongo_client(settings.mongodb_uri if settings else None)
    db_name = database_name or (settings.mongodb_database if settings else "shramii_voice_ai")
    return target_client[db_name]


def ensure_mongo_indexes(db: Database) -> None:
    """Create idempotent indexes for all MongoDB collections."""
    db["call_transcripts"].create_index(
        [("conversation_id", ASCENDING)], unique=True, name="uq_call_transcripts_conversation_id"
    )
    db["call_transcripts"].create_index(
        [("visit_id", ASCENDING)], name="ix_call_transcripts_visit_id"
    )
    db["call_transcripts"].create_index(
        [("customer_id", ASCENDING)], name="ix_call_transcripts_customer_id"
    )

    db["extracted_details"].create_index(
        [("visit_id", ASCENDING)], unique=True, name="uq_extracted_details_visit_id"
    )

    db["agent_decision_logs"].create_index(
        [("visit_id", ASCENDING), ("timestamp", DESCENDING)],
        name="ix_agent_decision_logs_visit_ts",
    )
    db["agent_decision_logs"].create_index(
        [("human_handoff_required", ASCENDING)],
        name="ix_agent_decision_logs_handoff",
    )


def check_mongo_connection(
    mongodb_uri: str | None = None,
    database_name: str | None = None,
) -> tuple[bool, str]:
    """Verify MongoDB connectivity and return (ok, detail_message)."""
    client: MongoClient | None = None
    try:
        settings = get_settings() if (mongodb_uri is None or database_name is None) else None
        uri = mongodb_uri or (settings.mongodb_uri if settings else "")
        db_name = database_name or (settings.mongodb_database if settings else "")
        client = create_mongo_client(uri)
        info = client.server_info()
        client[db_name].command("ping")
        return True, f"Connected to MongoDB {info.get('version', 'unknown')} (db={db_name})"
    except PyMongoError as exc:
        return False, f"MongoDB connection failed: {exc}"
    except Exception as exc:
        return False, f"MongoDB configuration/connection error: {exc}"
    finally:
        if client is not None:
            client.close()
