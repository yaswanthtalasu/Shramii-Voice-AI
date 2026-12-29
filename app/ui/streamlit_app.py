"""Phase 5 Streamlit Interactive Chat Simulator & Operations Dashboard."""

from __future__ import annotations

import re
import sys
import uuid
from pathlib import Path
from typing import Any

import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import joinedload

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.agents.llm_adapter import GeminiDetailExtractor
from app.config import ConfigurationError, get_settings
from app.constants import TimeSlot
from app.database.mongodb import (
    check_mongo_connection,
    create_mongo_client,
    get_mongo_database,
)
from app.database.models.tables import FinalSchedule, Visit, WaitingListEntry
from app.database.postgres import (
    check_postgres_connection,
    create_postgres_engine,
    create_session_factory,
    get_db_session,
)
from app.database.repositories.mongo_repo import MongoRepository
from app.database.repositories.postgres_repo import PostgresRepository
from app.rag.faq_rag import ApplianceFAQRAG
from app.schemas.conversation import DetailExtractionResult
from app.services.mock_data import get_tomorrow_ist
from app.services.ports import DetailExtractorLLM
from app.services.scheduling_service import SchedulingService
from app.services.tracing import configure_langsmith_tracing
from app.workflows.appointment_graph import build_end_to_end_graph
from app.workflows.phase2_graph import ConversationState

_LANDMARK_PATTERN = re.compile(
    r"((?:near|opposite|behind|next\s+to)\s+[^,.\n]+|"
    r"[^,.\n]+\s+(?:ke\s+paas|ke\s+peeche|ke\s+samne|के\s+पास|के\s+पीछे|के\s+सामने))",
    re.IGNORECASE,
)


class SafeSimulatorFallbackLLM(DetailExtractorLLM):
    """Offline fallback extractor used only when live Gemini is disabled.

    Never fabricates landmarks or slots; extracts only explicit evidence.
    """

    def extract(
        self,
        *,
        customer_text: str,
        language: str,
        appliance_type: str,
        existing_details: dict[str, Any],
    ) -> DetailExtractionResult:
        text = customer_text.lower()
        if any(p in text for p in ("burning smell", "smoke", "sparks", "jalne ki badbu", "dhuan")):
            return DetailExtractionResult(
                is_urgent_safety=True,
                urgency_reason="[Fallback] Safety hazard reported.",
            )
        if any(p in text for p in ("do not call", "don't call", "call mat karo", "दोबारा कॉल मत")):
            return DetailExtractionResult(is_opt_out=True)
        if any(p in text for p in ("price", "cost", "charge", "kitna paisa", "warranty")):
            return DetailExtractionResult(is_faq_request=True, faq_topic="pricing_or_policy")
        if "not be home" in text or "nahi rahunga" in text:
            return DetailExtractionResult(
                is_contradiction=True,
                contradiction_reason="[Fallback] Customer contradicted confirmation.",
            )
        if "after lunch" in text or "shaam ko" in text or "maybe" in text:
            return DetailExtractionResult(
                is_vague_time=True,
                vague_time_phrase=customer_text.strip(),
            )

        slot = None
        for s in TimeSlot:
            if s.value in customer_text:
                slot = s
                break

        landmark_match = _LANDMARK_PATTERN.search(customer_text)
        extracted_landmark = landmark_match.group(1).strip() if landmark_match else None

        # Only extract issue if text is not solely a slot/landmark fragment
        issue_candidate = customer_text.strip()
        if slot and issue_candidate == slot.value:
            issue_candidate = ""
        elif landmark_match and issue_candidate == landmark_match.group(0).strip():
            issue_candidate = ""

        return DetailExtractionResult(
            appliance_issue=issue_candidate or existing_details.get("appliance_issue"),
            landmark=extracted_landmark or existing_details.get("landmark"),
            preferred_time_slot=slot,
            reason="Extracted explicit facts via offline fallback (no fabricated values).",
        )


def _load_dashboard_data(database_url: str, mongodb_uri: str, mongodb_db: str) -> dict[str, Any]:
    tomorrow = get_tomorrow_ist()
    engine = create_postgres_engine(database_url)
    factory = create_session_factory(engine)
    mongo_client = create_mongo_client(mongodb_uri)
    try:
        with get_db_session(factory) as session:
            visits = list(
                session.scalars(
                    select(Visit)
                    .options(joinedload(Visit.customer))
                    .where(Visit.scheduled_date == tomorrow)
                    .order_by(Visit.original_time_slot, Visit.visit_id)
                )
            )
            schedule = list(
                session.scalars(
                    select(FinalSchedule)
                    .options(
                        joinedload(FinalSchedule.technician),
                        joinedload(FinalSchedule.visit).joinedload(Visit.customer),
                    )
                    .where(FinalSchedule.scheduled_date == tomorrow)
                    .order_by(FinalSchedule.technician_id, FinalSchedule.time_slot)
                )
            )
            waiting = list(
                session.scalars(
                    select(WaitingListEntry)
                    .options(joinedload(WaitingListEntry.customer))
                    .order_by(WaitingListEntry.priority, WaitingListEntry.created_at)
                )
            )

        db = get_mongo_database(mongo_client, mongodb_db)
        handoff_logs = list(
            db["agent_decision_logs"]
            .find({"human_handoff_required": True}, {"_id": 0})
            .sort("timestamp", -1)
            .limit(20)
        )
        return {
            "tomorrow": tomorrow,
            "visits": visits,
            "schedule": schedule,
            "waiting": waiting,
            "handoff_logs": handoff_logs,
        }
    finally:
        mongo_client.close()
        engine.dispose()


def _invoke_graph_turn(
    *,
    settings: Any,
    use_live_gemini: bool,
    state: ConversationState,
) -> ConversationState:
    """Open short-lived DB connections for one graph invocation, commit, and close."""
    llm: DetailExtractorLLM = (
        GeminiDetailExtractor(
            api_key=settings.gemini_api_key,
            model_name=settings.gemini_model,
        )
        if use_live_gemini
        else SafeSimulatorFallbackLLM()
    )
    engine = create_postgres_engine(settings.database_url)
    factory = create_session_factory(engine)
    mongo_client = create_mongo_client(settings.mongodb_uri)
    try:
        mongo_db = get_mongo_database(mongo_client, settings.mongodb_database)
        mongo_repo = MongoRepository(mongo_db)
        with get_db_session(factory) as session:
            pg_repo = PostgresRepository(session)
            scheduling = SchedulingService(session)
            graph = build_end_to_end_graph(
                pg_repo=pg_repo,
                mongo_repo=mongo_repo,
                detail_llm=llm,
                scheduling_service=scheduling,
                faq_port=ApplianceFAQRAG(),
            )
            return graph.invoke(state)
    finally:
        mongo_client.close()
        engine.dispose()


def _new_interactive_state(visit: Visit) -> ConversationState:
    return {
        "run_id": f"ui-run-{uuid.uuid4().hex[:10]}",
        "conversation_id": f"chat-{str(visit.visit_id)[:8]}-{uuid.uuid4().hex[:6]}",
        "visit_id": str(visit.visit_id),
        "customer_id": str(visit.customer_id),
        "customer_name": visit.customer.name,
        "appliance_type": visit.appliance_type,
        "scheduled_date": visit.scheduled_date.isoformat(),
        "original_time_slot": visit.original_time_slot,
        "language": visit.customer.preferred_language,
        "customer_inputs": [],
        "turn_index": 0,
        "processed_turn_ids": [],
        "call_attempts": 0,
        "max_call_attempts": 3,
        "clarification_attempts": 0,
        "max_clarification_attempts": 2,
        "collected_details": {},
        "messages": [],
        "human_handoff_required": False,
        "interactive_mode": True,
        "current_stage": "init",
        "awaiting_input": True,
        "simulate_no_answer": False,
    }


def main() -> None:
    st.set_page_config(page_title="Shramii Voice AI — Appointment Manager", layout="wide")
    st.title("Shramii Voice AI — Appointment Management Simulator")
    st.caption("Text-based multi-agent workflow (LangGraph + PostgreSQL + MongoDB + FAISS RAG)")

    try:
        settings = get_settings()
    except ConfigurationError as exc:
        st.error(f"Configuration error: {exc}")
        return

    ls_ok, ls_msg = configure_langsmith_tracing(settings)

    with st.sidebar:
        st.header("System Health")
        pg_ok, pg_msg = check_postgres_connection(settings.database_url)
        mg_ok, mg_msg = check_mongo_connection(settings.mongodb_uri, settings.mongodb_database)
        st.markdown(f"**PostgreSQL:** {'🟢 Online' if pg_ok else '🔴 Offline'}")
        if not pg_ok:
            st.caption(pg_msg)
        st.markdown(f"**MongoDB:** {'🟢 Online' if mg_ok else '🔴 Offline'}")
        if not mg_ok:
            st.caption(mg_msg)
        st.markdown(
            f"**Gemini LLM:** {'🟢 Configured' if settings.gemini_api_key else '🟡 Fallback Mode'}"
        )
        st.markdown(f"**LangSmith:** {'🟢 Active' if ls_ok else '🟡 Unconfigured'}")
        st.caption(ls_msg)

        use_live_gemini = st.checkbox(
            "Use Live Gemini API",
            value=bool(settings.gemini_api_key),
            disabled=not bool(settings.gemini_api_key),
        )
        sim_mode = st.radio(
            "Simulator Mode",
            ["Interactive Chat (Default)", "Batch / Scenario Test"],
            index=0,
        )

    if not (pg_ok and mg_ok):
        st.warning("Both PostgreSQL and MongoDB must be online to run live dashboard persistence.")
        return

    data = _load_dashboard_data(
        settings.database_url, settings.mongodb_uri, settings.mongodb_database
    )

    tab_sim, tab_sched, tab_wait = st.tabs(
        ["Text Simulator", "Tomorrow Schedule (By Technician)", "Waiting List & Human Handoff"]
    )

    with tab_sim:
        visits = data["visits"]
        if not visits:
            st.info("No visits found for tomorrow. Run `python scripts/seed_data.py` first.")
        else:
            visit_labels = {
                f"{v.customer.name} | {v.appliance_type} | {v.original_time_slot} | [{v.status}]": v
                for v in visits
            }
            selected_label = st.selectbox("Select Booked Visit", list(visit_labels.keys()))
            selected_visit = visit_labels[selected_label]
            vid_key = str(selected_visit.visit_id)

            if sim_mode == "Interactive Chat (Default)":
                if "chat_sessions" not in st.session_state:
                    st.session_state["chat_sessions"] = {}

                col_info, col_actions = st.columns([3, 2])
                with col_info:
                    st.caption(
                        f"DB Status: `{selected_visit.status}` | "
                        f"Language: `{selected_visit.customer.preferred_language}` | "
                        f"Do Not Call: `{selected_visit.customer.do_not_call}`"
                    )
                with col_actions:
                    b1, b2 = st.columns(2)
                    if b1.button("Start New Chat for This Visit", key=f"new_chat_{vid_key}"):
                        init_s = _new_interactive_state(selected_visit)
                        st.session_state["chat_sessions"][vid_key] = _invoke_graph_turn(
                            settings=settings,
                            use_live_gemini=use_live_gemini,
                            state=init_s,
                        )
                        st.rerun()

                if vid_key not in st.session_state["chat_sessions"]:
                    init_s = _new_interactive_state(selected_visit)
                    st.session_state["chat_sessions"][vid_key] = _invoke_graph_turn(
                        settings=settings,
                        use_live_gemini=use_live_gemini,
                        state=init_s,
                    )

                chat_state: ConversationState = st.session_state["chat_sessions"][vid_key]

                m1, m2, m3, m4 = st.columns(4)
                m1.metric("Stage", str(chat_state.get("current_stage", "init")))
                m2.metric("Turn Index", str(chat_state.get("turn_index", 0)))
                m3.metric("Terminal Status", str(chat_state.get("terminal_status") or "Active"))
                m4.metric("Human Handoff", str(chat_state.get("human_handoff_required", False)))
                st.caption(f"Conversation ID: `{chat_state.get('conversation_id')}`")

                for msg in chat_state.get("messages", []):
                    st.chat_message(msg["role"]).write(msg["content"])

                if chat_state.get("terminal_status"):
                    st.info(
                        f"Session finished (`{chat_state['terminal_status']}`): "
                        f"{chat_state.get('decision_reason')}. "
                        "Click 'Start New Chat for This Visit' or select another sample visit."
                    )
                else:
                    if b2.button("Simulate No Answer", key=f"no_ans_{vid_key}"):
                        next_state = dict(chat_state)
                        next_state["simulate_no_answer"] = True
                        st.session_state["chat_sessions"][vid_key] = _invoke_graph_turn(
                            settings=settings,
                            use_live_gemini=use_live_gemini,
                            state=next_state,  # type: ignore[arg-type]
                        )
                        st.rerun()

                    user_reply = st.chat_input(
                        "Reply as customer (1 Confirm, 2 Cancel, 3 Reschedule, or EN/HI text)..."
                    )
                    if user_reply:
                        next_state = dict(chat_state)
                        next_state["customer_inputs"] = [
                            *chat_state.get("customer_inputs", []),
                            user_reply.strip(),
                        ]
                        st.session_state["chat_sessions"][vid_key] = _invoke_graph_turn(
                            settings=settings,
                            use_live_gemini=use_live_gemini,
                            state=next_state,  # type: ignore[arg-type]
                        )
                        st.rerun()

                with st.expander("Structured State & Decision Details", expanded=False):
                    st.json(
                        {
                            "collected_details": chat_state.get("collected_details"),
                            "decision_reason": chat_state.get("decision_reason"),
                            "decision_handoff_payload": chat_state.get("decision_handoff_payload"),
                        }
                    )

            else:
                # Batch / Scenario Test Mode (retained unchanged for all assignment scenarios)
                turns_raw = st.text_area(
                    "Simulated Customer Turns (one per line)",
                    value="1\nAC blowing warm air near Indiranagar Metro, 09:00-11:00",
                    height=100,
                )
                if "sim_run_counter" not in st.session_state:
                    st.session_state["sim_run_counter"] = 0

                if st.button("Run LangGraph Simulation", type="primary"):
                    turns = [line.strip() for line in turns_raw.splitlines() if line.strip()]
                    if not turns:
                        turns = [""]
                    run_key = f"{selected_visit.visit_id}:{st.session_state['sim_run_counter']}"
                    st.session_state["sim_run_counter"] += 1
                    batch_state: ConversationState = {
                        "run_id": f"batch-{uuid.uuid4().hex[:8]}",
                        "conversation_id": f"ui-{run_key}-{uuid.uuid4().hex[:6]}",
                        "visit_id": str(selected_visit.visit_id),
                        "customer_id": str(selected_visit.customer_id),
                        "customer_name": selected_visit.customer.name,
                        "appliance_type": selected_visit.appliance_type,
                        "scheduled_date": selected_visit.scheduled_date.isoformat(),
                        "original_time_slot": selected_visit.original_time_slot,
                        "language": selected_visit.customer.preferred_language,
                        "customer_inputs": turns,
                        "turn_index": 0,
                        "processed_turn_ids": [],
                        "call_attempts": 0,
                        "max_call_attempts": 3,
                        "clarification_attempts": 0,
                        "max_clarification_attempts": 2,
                        "collected_details": {},
                        "messages": [],
                        "human_handoff_required": False,
                        "interactive_mode": False,
                    }
                    st.session_state["last_sim_result"] = _invoke_graph_turn(
                        settings=settings,
                        use_live_gemini=use_live_gemini,
                        state=batch_state,
                    )

                if "last_sim_result" in st.session_state:
                    res = st.session_state["last_sim_result"]
                    st.subheader("Simulation Outcome")
                    c1, c2, c3 = st.columns(3)
                    c1.metric("Terminal Status", str(res.get("terminal_status")))
                    c2.metric("Human Handoff", str(res.get("human_handoff_required")))
                    c3.metric("Call Attempts", str(res.get("call_attempts", 0)))
                    st.info(f"Decision Reason: {res.get('decision_reason')}")
                    st.json(
                        {
                            "collected_details": res.get("collected_details"),
                            "decision_handoff_payload": res.get("decision_handoff_payload"),
                        }
                    )
                    for msg in res.get("messages", []):
                        st.chat_message(msg["role"]).write(msg["content"])

    with tab_sched:
        st.subheader(f"Schedule for {data['tomorrow'].isoformat()} (Asia/Kolkata)")
        grouped: dict[str, list[dict[str, Any]]] = {}
        for alloc in data["schedule"]:
            t_name = f"{alloc.technician.name} ({', '.join(alloc.technician.specialization)})"
            grouped.setdefault(t_name, []).append(
                {
                    "Time Slot": alloc.time_slot,
                    "Customer": alloc.visit.customer.name,
                    "Appliance": alloc.visit.appliance_type,
                    "Visit Status": alloc.visit.status,
                }
            )
        for tech_label, rows in grouped.items():
            st.markdown(f"#### {tech_label}")
            st.table(rows)

    with tab_wait:
        col_w, col_h = st.columns(2)
        with col_w:
            st.subheader("Waiting List")
            st.table(
                [
                    {
                        "Customer": w.customer.name,
                        "Appliance": w.appliance_type,
                        "Slot": w.preferred_time_slot,
                        "Priority": w.priority,
                        "Status": w.status,
                    }
                    for w in data["waiting"]
                ]
            )
        with col_h:
            st.subheader("Human Handoff Queue (MongoDB)")
            if data["handoff_logs"]:
                st.table(
                    [
                        {
                            "Visit ID": log.get("visit_id", "")[:8],
                            "Agent": log.get("agent_name"),
                            "Action": log.get("action"),
                            "Reason": log.get("decision_reason"),
                        }
                        for log in data["handoff_logs"]
                    ]
                )
            else:
                st.info("No human handoffs logged yet.")


if __name__ == "__main__":
    main()
