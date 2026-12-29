"""Integration tests against a real MongoDB instance."""

from __future__ import annotations

import uuid

import pytest
from pymongo.database import Database

from app.constants import ConversationStatus, Language, TimeSlot, UrgencyLevel
from app.database.mongodb import ensure_mongo_indexes
from app.database.repositories.mongo_repo import MongoRepository
from app.schemas.mongodb import (
    AgentDecisionLogDocument,
    CallTranscriptDocument,
    TranscriptMessage,
)
from app.services.mock_data import BOOKED_VISITS_SPEC, seed_mongo_data

pytestmark = pytest.mark.integration


def test_mongo_indexes_and_idempotent_seed(mongo_db: Database) -> None:
    ensure_mongo_indexes(mongo_db)
    repo = MongoRepository(mongo_db)

    first_count = seed_mongo_data(repo)
    second_count = seed_mongo_data(repo)

    assert first_count == len(BOOKED_VISITS_SPEC) == 10
    assert second_count == 10
    assert mongo_db["extracted_details"].count_documents({}) == 10

    indexes = mongo_db["call_transcripts"].index_information()
    assert "uq_call_transcripts_conversation_id" in indexes
    assert "ix_call_transcripts_visit_id" in indexes


def test_mongo_transcript_and_decision_log_persistence(mongo_db: Database) -> None:
    repo = MongoRepository(mongo_db)
    visit_id = str(uuid.uuid4())
    customer_id = str(uuid.uuid4())
    conversation_id = f"conv-{uuid.uuid4()}"

    transcript = CallTranscriptDocument(
        conversation_id=conversation_id,
        visit_id=visit_id,
        customer_id=customer_id,
        language=Language.HINDI,
        messages=[
            TranscriptMessage(
                role="agent",
                content="Namaste, kal aapka AC repair visit 09:00-11:00 ke liye scheduled hai.",
            ),
            TranscriptMessage(
                role="customer",
                content="Haan, kal subah 9 se 11 theek rahega.",
            ),
        ],
        conversation_status=ConversationStatus.COMPLETED,
    )
    repo.upsert_call_transcript(transcript)

    fetched = repo.get_call_transcript(conversation_id)
    assert fetched is not None
    assert fetched["visit_id"] == visit_id
    assert fetched["language"] == "hi"
    assert len(fetched["messages"]) == 2

    log = AgentDecisionLogDocument(
        visit_id=visit_id,
        agent_name="DecisionAgent",
        action="confirm_visit",
        decision_reason="Customer explicitly confirmed 09:00-11:00 slot in Hindi.",
        human_handoff_required=False,
    )
    repo.insert_decision_log(log)

    logs = repo.get_decision_logs_by_visit(visit_id)
    assert len(logs) == 1
    assert logs[0]["action"] == "confirm_visit"
    assert logs[0]["human_handoff_required"] is False
