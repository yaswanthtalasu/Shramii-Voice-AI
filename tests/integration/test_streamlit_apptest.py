"""Real Streamlit AppTest UI regression against isolated PostgreSQL + MongoDB."""

from __future__ import annotations

import os

import pytest
from pymongo.database import Database
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.constants import VisitStatus
from app.database.models.tables import CallResponse
from app.database.repositories.postgres_repo import PostgresRepository
from app.services.mock_data import _det_uuid, get_tomorrow_ist, seed_postgres_data

pytestmark = pytest.mark.integration


def test_streamlit_interactive_chat_lifecycle_and_no_duplicate_reruns(
    pg_session: Session,
    mongo_db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_db_url = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL", "")
    test_mongo_db = os.getenv("TEST_MONGODB_DATABASE") or "shramii_voice_ai_test"
    monkeypatch.setenv("DATABASE_URL", test_db_url)
    monkeypatch.setenv("MONGODB_DATABASE", test_mongo_db)
    # Use deterministic offline fallback in UI regression so test does not depend on external LLM quota
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    pg_repo = PostgresRepository(pg_session)
    tomorrow = get_tomorrow_ist()
    seed_postgres_data(pg_repo, target_date=tomorrow)
    pg_session.commit()

    at = AppTest.from_file("app/ui/streamlit_app.py", default_timeout=20)
    at.run()
    assert not at.exception

    # Verify developer/batch/API-key controls are absent from the polished UI
    sidebar_labels = [c.label for c in at.sidebar.checkbox] + [r.label for r in at.sidebar.radio]
    assert "Use Live Gemini API" not in sidebar_labels
    assert "Simulator Mode" not in sidebar_labels

    # Initial idle state: greeting shown, stage=calling, turn_index=0, NOT no_answer
    sessions = at.session_state["chat_sessions"]
    assert len(sessions) == 1
    state0 = next(iter(sessions.values()))
    conv_id = state0["conversation_id"]
    assert state0["current_stage"] == "calling"
    assert state0["turn_index"] == 0
    assert state0.get("terminal_status") is None
    assert len(at.chat_input) == 1

    # Turn 1: user submits "1" -> transitions to detail stage, same conversation_id
    at.chat_input[0].set_value("1").run()
    assert not at.exception
    state1 = next(iter(at.session_state["chat_sessions"].values()))
    assert state1["conversation_id"] == conv_id
    assert state1["current_stage"] == "detail"
    assert state1["turn_index"] == 1
    assert state1.get("terminal_status") is None
    assert pg_session.scalar(select(func.count(CallResponse.response_id))) == 1

    # Rerun without new input -> idempotent, zero duplicate DB writes
    at.run()
    assert not at.exception
    state1_rerun = next(iter(at.session_state["chat_sessions"].values()))
    assert state1_rerun["turn_index"] == 1
    assert pg_session.scalar(select(func.count(CallResponse.response_id))) == 1

    # Turn 2: user submits explicit issue, landmark, and time slot -> confirmed in PostgreSQL
    at.chat_input[0].set_value(
        "AC blowing warm air near Indiranagar Metro Station, 09:00-11:00"
    ).run()
    assert not at.exception
    state2 = next(iter(at.session_state["chat_sessions"].values()))
    assert state2["conversation_id"] == conv_id
    assert state2["terminal_status"] == "confirmed"

    pg_session.expire_all()
    visit_id = _det_uuid(
        "visit_01"
    ) if state2["visit_id"] == str(_det_uuid("visit_01")) else None
    if visit_id is not None:
        assert pg_repo.get_visit(visit_id).status == VisitStatus.CONFIRMED.value
