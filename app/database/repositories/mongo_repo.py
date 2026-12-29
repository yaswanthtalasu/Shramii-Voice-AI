"""MongoDB repository functions for transcripts, extracted details, and decision logs."""

from __future__ import annotations

from typing import Any

from pymongo import DESCENDING
from pymongo.database import Database

from app.schemas.mongodb import (
    AgentDecisionLogDocument,
    CallTranscriptDocument,
    ExtractedDetailsDocument,
)


class MongoRepository:
    """Data-access layer for MongoDB conversational and audit collections."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.call_transcripts = db["call_transcripts"]
        self.extracted_details = db["extracted_details"]
        self.agent_decision_logs = db["agent_decision_logs"]

    # ------------------------------------------------------------------
    # call_transcripts
    # ------------------------------------------------------------------
    def upsert_call_transcript(self, doc: CallTranscriptDocument) -> dict[str, Any]:
        payload = doc.to_mongo()
        self.call_transcripts.update_one(
            {"conversation_id": doc.conversation_id},
            {"$set": payload},
            upsert=True,
        )
        return payload

    def get_call_transcript(self, conversation_id: str) -> dict[str, Any] | None:
        return self.call_transcripts.find_one(
            {"conversation_id": conversation_id}, {"_id": 0}
        )

    def get_transcripts_by_visit(self, visit_id: str) -> list[dict[str, Any]]:
        return list(
            self.call_transcripts.find({"visit_id": visit_id}, {"_id": 0})
        )

    # ------------------------------------------------------------------
    # extracted_details
    # ------------------------------------------------------------------
    def upsert_extracted_details(
        self, doc: ExtractedDetailsDocument
    ) -> dict[str, Any]:
        payload = doc.to_mongo()
        self.extracted_details.update_one(
            {"visit_id": doc.visit_id},
            {"$set": payload},
            upsert=True,
        )
        return payload

    def get_extracted_details(self, visit_id: str) -> dict[str, Any] | None:
        return self.extracted_details.find_one({"visit_id": visit_id}, {"_id": 0})

    # ------------------------------------------------------------------
    # agent_decision_logs
    # ------------------------------------------------------------------
    def insert_decision_log(self, doc: AgentDecisionLogDocument) -> dict[str, Any]:
        payload = doc.to_mongo()
        self.agent_decision_logs.insert_one(dict(payload))
        return payload

    def get_decision_logs_by_visit(self, visit_id: str) -> list[dict[str, Any]]:
        return list(
            self.agent_decision_logs.find({"visit_id": visit_id}, {"_id": 0}).sort(
                "timestamp", DESCENDING
            )
        )
