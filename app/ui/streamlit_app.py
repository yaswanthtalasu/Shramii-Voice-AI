"""Shramii Voice AI — Appointment Management Simulator & Operations Dashboard."""

from __future__ import annotations

import re
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import joinedload

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.agents.llm_adapter import GeminiDetailExtractor
from app.config import ConfigurationError, load_settings
from app.constants import (
    APP_TIMEZONE,
    ApplianceType,
    Language,
    TimeSlot,
    VALID_TIME_SLOTS,
    VisitStatus,
    WaitingListPriority,
)
from app.database.mongodb import (
    check_mongo_connection,
    create_mongo_client,
    get_mongo_database,
)
from app.database.models.tables import Customer, FinalSchedule, Technician, Visit, WaitingListEntry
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
from app.services.booking_service import (
    BookingService,
    ensure_technicians_preloaded,
    is_seeded_mock_visit,
)
from app.services.mock_data import get_tomorrow_ist
from app.services.ports import DetailExtractorLLM
from app.services.scheduling_service import SchedulingService
from app.services.tracing import configure_langsmith_tracing
from app.workflows.appointment_graph import build_end_to_end_graph
from app.workflows.phase2_graph import ConversationState

STATE_SCHEMA_VERSION = 2

_LANDMARK_PATTERN = re.compile(
    r"((?:near|opposite|behind|next\s+to)\s+[^,.\n]+|"
    r"[^,.\n]+\s+(?:ke\s+paas|ke\s+peeche|ke\s+samne|के\s+पास|के\s+पीछे|के\s+सामने))",
    re.IGNORECASE,
)


class SafeSimulatorFallbackLLM(DetailExtractorLLM):
    """Offline fallback extractor used only when live Gemini is unconfigured.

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


def _load_dashboard_data(
    database_url: str,
    mongodb_uri: str,
    mongodb_db: str,
    target_date: date | None = None,
) -> dict[str, Any]:
    tomorrow = get_tomorrow_ist()
    engine = create_postgres_engine(database_url)
    factory = create_session_factory(engine)
    mongo_client = create_mongo_client(mongodb_uri)
    try:
        with get_db_session(factory) as session:
            ensure_technicians_preloaded(session)
            customers = list(
                session.scalars(select(Customer).order_by(Customer.created_at.desc()))
            )
            technicians = list(
                session.scalars(select(Technician).order_by(Technician.name.asc()))
            )
            visit_stmt = (
                select(Visit)
                .options(
                    joinedload(Visit.customer),
                    joinedload(Visit.final_schedule).joinedload(FinalSchedule.technician),
                )
                .order_by(Visit.scheduled_date.asc(), Visit.original_time_slot.asc())
            )
            if target_date is not None:
                visit_stmt = visit_stmt.where(Visit.scheduled_date == target_date)
            visits = list(session.scalars(visit_stmt))

            sched_date = target_date or tomorrow
            schedule = list(
                session.scalars(
                    select(FinalSchedule)
                    .options(
                        joinedload(FinalSchedule.technician),
                        joinedload(FinalSchedule.visit).joinedload(Visit.customer),
                    )
                    .where(FinalSchedule.scheduled_date == sched_date)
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
            audit_summary = BookingService(session).audit_database_records()

        db = get_mongo_database(mongo_client, mongodb_db)
        handoff_logs = list(
            db["agent_decision_logs"]
            .find({"human_handoff_required": True}, {"_id": 0})
            .sort("timestamp", -1)
            .limit(50)
        )
        return {
            "tomorrow": tomorrow,
            "customers": customers,
            "technicians": technicians,
            "visits": visits,
            "schedule": schedule,
            "waiting": waiting,
            "handoff_logs": handoff_logs,
            "audit": audit_summary,
        }
    finally:
        mongo_client.close()
        engine.dispose()


def _invoke_graph_turn(
    *,
    settings: Any,
    state: ConversationState,
) -> ConversationState:
    """Open short-lived DB connections for one graph invocation, commit, and close."""
    llm: DetailExtractorLLM = (
        GeminiDetailExtractor(
            api_key=settings.gemini_api_key,
            model_name=settings.gemini_model,
        )
        if settings.gemini_api_key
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
            result = dict(graph.invoke(state))
            result["schema_version"] = STATE_SCHEMA_VERSION
            return result  # type: ignore[return-value]
    finally:
        mongo_client.close()
        engine.dispose()


def _new_interactive_state(visit: Visit) -> dict[str, Any]:
    return {
        "schema_version": STATE_SCHEMA_VERSION,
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
        "terminal_status": None,
        "human_handoff_required": False,
        "interactive_mode": True,
        "current_stage": "init",
        "awaiting_input": True,
        "simulate_no_answer": False,
    }


def _status_badge(status: str | None) -> str:
    label = (status or "active").replace("_", " ").title()
    return f"`{label}`"


def main() -> None:
    st.set_page_config(
        page_title="Shramii Appliance Care — Appointment Manager",
        layout="wide",
    )
    st.markdown(
        """
        <style>
        .block-container { padding-top: 1.5rem; padding-bottom: 2rem; }
        div[data-testid="stMetricValue"] { font-size: 1.35rem; }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.title("Shramii Appliance Care — Appointment Operations")
    st.caption("Conversational Appointment Confirmation, Rescheduling & Technician Dispatch")

    try:
        settings = load_settings()
    except ConfigurationError as exc:
        st.error(f"Configuration error: {exc}")
        return

    # Configure tracing silently in backend without exposing provider keys or status controls
    configure_langsmith_tracing(settings)

    pg_ok, pg_msg = check_postgres_connection(settings.database_url)
    mg_ok, mg_msg = check_mongo_connection(settings.mongodb_uri, settings.mongodb_database)

    if not (pg_ok and mg_ok):
        st.error("Database service unavailable. Please ensure PostgreSQL and MongoDB are running.")
        if not pg_ok:
            st.caption(pg_msg)
        if not mg_ok:
            st.caption(mg_msg)
        return

    data = _load_dashboard_data(
        settings.database_url, settings.mongodb_uri, settings.mongodb_database
    )

    # Prioritize user-created bookings before benchmark mock records
    all_visits: list[Visit] = sorted(
        data["visits"],
        key=lambda v: (is_seeded_mock_visit(v.visit_id), v.scheduled_date, v.original_time_slot),
    )

    with st.sidebar:
        st.subheader("Operations Overview")
        dataset_scope = st.radio(
            "Booking View",
            ["All Bookings", "User-Created Only", "Demo Benchmark (10 Mock)"],
            index=0,
        )
        st.divider()
        active_count = sum(
            1 for v in all_visits if v.status not in {VisitStatus.CANCELLED.value, VisitStatus.COMPLETED.value}
        )
        st.metric("Active Appointments", active_count)
        st.metric("Available Technicians", len(data["technicians"]))
        st.metric(
            "Waiting List",
            sum(1 for w in data["waiting"] if w.status == "waiting"),
        )

    if dataset_scope == "User-Created Only":
        scoped_visits = [v for v in all_visits if not is_seeded_mock_visit(v.visit_id)]
    elif dataset_scope == "Demo Benchmark (10 Mock)":
        scoped_visits = [v for v in all_visits if is_seeded_mock_visit(v.visit_id)]
    else:
        scoped_visits = all_visits

    tab_sim, tab_manage, tab_bookings, tab_avail, tab_wait = st.tabs(
        [
            "Text Simulator",
            "Customers & New Booking",
            "Bookings & Schedule",
            "Technician Availability",
            "Waiting List & Human Handoff",
        ]
    )

    with tab_sim:
        if not scoped_visits:
            st.info(
                "No bookings in the selected view. Add a customer & appointment in "
                "**Customers & New Booking** or switch **Booking View** in the sidebar."
            )
        else:
            visit_labels = {
                f"{v.customer.name} — {v.appliance_type} ({v.scheduled_date} · {v.original_time_slot}) [{v.status}]": v
                for v in scoped_visits
            }
            selected_label = st.selectbox("Select Appointment", list(visit_labels.keys()))
            selected_visit = visit_labels[selected_label]
            vid_key = str(selected_visit.visit_id)

            if "chat_sessions" not in st.session_state:
                st.session_state["chat_sessions"] = {}

            existing_state = st.session_state["chat_sessions"].get(vid_key)
            if (
                existing_state is None
                or existing_state.get("schema_version") != STATE_SCHEMA_VERSION
            ):
                init_s = _new_interactive_state(selected_visit)
                st.session_state["chat_sessions"][vid_key] = _invoke_graph_turn(
                    settings=settings,
                    state=init_s,  # type: ignore[arg-type]
                )

            chat_state: dict[str, Any] = st.session_state["chat_sessions"][vid_key]

            with st.container(border=True):
                c1, c2, c3, c4 = st.columns(4)
                c1.markdown(f"**Customer**\n\n{selected_visit.customer.name}")
                c2.markdown(f"**Appliance**\n\n{selected_visit.appliance_type}")
                c3.markdown(
                    f"**Scheduled Slot**\n\n{selected_visit.scheduled_date} · {selected_visit.original_time_slot}"
                )
                c4.markdown(
                    f"**Booking Status**\n\n{_status_badge(selected_visit.status)}"
                )

            col_b1, col_b2, _ = st.columns([1.4, 1.4, 3])
            if col_b1.button("Start New Chat", key=f"new_chat_{vid_key}"):
                init_s = _new_interactive_state(selected_visit)
                st.session_state["chat_sessions"][vid_key] = _invoke_graph_turn(
                    settings=settings,
                    state=init_s,  # type: ignore[arg-type]
                )
                st.rerun()

            if not chat_state.get("terminal_status"):
                if col_b2.button("Simulate No Answer", key=f"no_ans_{vid_key}"):
                    next_state = dict(chat_state)
                    next_state["simulate_no_answer"] = True
                    st.session_state["chat_sessions"][vid_key] = _invoke_graph_turn(
                        settings=settings,
                        state=next_state,  # type: ignore[arg-type]
                    )
                    st.rerun()

            for msg in chat_state.get("messages", []):
                st.chat_message(msg["role"]).write(msg["content"])

            if chat_state.get("terminal_status"):
                st.info(
                    f"**Conversation Complete** ({_status_badge(chat_state['terminal_status'])}): "
                    f"{chat_state.get('decision_reason')}. "
                    "Click **Start New Chat** or select another appointment above."
                )
            else:
                user_reply = st.chat_input(
                    "Reply as customer (1 Confirm, 2 Cancel, 3 Reschedule, or English/Hindi message)..."
                )
                if user_reply:
                    next_state = dict(chat_state)
                    next_state["customer_inputs"] = [
                        *chat_state.get("customer_inputs", []),
                        user_reply.strip(),
                    ]
                    st.session_state["chat_sessions"][vid_key] = _invoke_graph_turn(
                        settings=settings,
                        state=next_state,  # type: ignore[arg-type]
                    )
                    st.rerun()

            with st.expander("Technical Diagnostics (Optional)", expanded=False):
                st.json(
                    {
                        "conversation_id": chat_state.get("conversation_id"),
                        "stage": chat_state.get("current_stage"),
                        "turn_index": chat_state.get("turn_index"),
                        "terminal_status": chat_state.get("terminal_status"),
                        "human_handoff_required": chat_state.get("human_handoff_required"),
                        "collected_details": chat_state.get("collected_details"),
                        "decision_reason": chat_state.get("decision_reason"),
                        "decision_handoff_payload": chat_state.get("decision_handoff_payload"),
                    }
                )

    with tab_manage:
        st.subheader("Register Customer & Book Appointment")
        st.caption(
            "Technicians are preloaded by skill. Customers are matched by phone number to avoid duplicates."
        )
        cust_mode = st.radio(
            "Customer Selection",
            ["Add / Lookup by Phone", "Select Existing Customer"],
            horizontal=True,
        )

        selected_existing_cust: Customer | None = None
        if cust_mode == "Select Existing Customer" and data["customers"]:
            cust_map = {
                f"{c.name} ({c.phone_number}, {c.preferred_language})": c
                for c in data["customers"]
            }
            c_label = st.selectbox("Existing Customer", list(cust_map.keys()))
            selected_existing_cust = cust_map[c_label]

        col_d, col_a = st.columns(2)
        b_date = col_d.date_input("1. Date to Visit", value=data["tomorrow"], key="book_date_first")
        b_appliance = col_a.selectbox(
            "2. Appliance Type", [a.value for a in ApplianceType], key="book_appliance_first"
        )

        _eng_slots = create_postgres_engine(settings.database_url)
        try:
            with get_db_session(create_session_factory(_eng_slots)) as _s_slots:
                available_slots = SchedulingService(_s_slots).list_alternative_slots(
                    appliance_type=b_appliance,
                    target_date=b_date,
                )
        finally:
            _eng_slots.dispose()

        if available_slots:
            st.caption(f"Available slots for {b_appliance} on {b_date}: {', '.join(available_slots)}")
        else:
            st.warning(
                f"All slots are currently full for {b_appliance} on {b_date}. "
                "Please select another date or add the customer to the Waiting List."
            )

        with st.form("manual_booking_form", clear_on_submit=False):
            if selected_existing_cust is None:
                c_name = st.text_input("Customer Name")
                c_phone = st.text_input("Phone Number (e.g. +919876543210 or 9876543210)")
                c_lang = st.selectbox("Preferred Language", [Language.ENGLISH.value, Language.HINDI.value])
                c_addr = st.text_input("Address / Landmark")
            else:
                st.info(
                    f"Using existing customer: {selected_existing_cust.name} "
                    f"({selected_existing_cust.phone_number})"
                )
                c_name = selected_existing_cust.name
                c_phone = selected_existing_cust.phone_number
                c_lang = selected_existing_cust.preferred_language
                c_addr = selected_existing_cust.address

            if available_slots:
                b_slot = st.selectbox("3. Available Time Slot", available_slots)
                submitted = st.form_submit_button("Create Persistent Booking", type="primary")
                waitlist_submit = False
            else:
                b_slot = st.selectbox(
                    "3. Preferred Slot (Full — Waiting List Only)",
                    [s.value for s in TimeSlot],
                )
                submitted = False
                waitlist_submit = st.form_submit_button("All Slots Full — Add to Waiting List")

        if submitted or waitlist_submit:
            engine = create_postgres_engine(settings.database_url)
            factory = create_session_factory(engine)
            try:
                with get_db_session(factory) as session:
                    bsvc = BookingService(session)
                    if selected_existing_cust is None:
                        cust_obj, created_cust = bsvc.register_or_get_customer(
                            name=c_name,
                            phone_number=c_phone,
                            preferred_language=Language(c_lang),
                            address=c_addr,
                        )
                    else:
                        cust_obj, created_cust = selected_existing_cust, False

                    if waitlist_submit:
                        entry, added = bsvc.add_to_waiting_list(
                            customer_id=cust_obj.customer_id,
                            appliance_type=b_appliance,
                            preferred_date=b_date,
                            preferred_time_slot=TimeSlot(b_slot),
                            priority=WaitingListPriority.MEDIUM,
                        )
                        st.session_state["last_booking_feedback"] = {
                            "created_cust": created_cust,
                            "customer_id": str(cust_obj.customer_id),
                            "appliance": b_appliance,
                            "date": b_date.isoformat(),
                            "slot": b_slot,
                            "created": added,
                            "duplicate": not added,
                            "slot_full": False,
                            "alternatives": [],
                            "message": (
                                f"Added {cust_obj.name} to waiting list for {b_date} ({b_slot})."
                                if added
                                else "Customer is already on the waiting list for this slot."
                            ),
                        }
                    else:
                        outcome = bsvc.create_booking(
                            customer_id=cust_obj.customer_id,
                            appliance_type=b_appliance,
                            scheduled_date=b_date,
                            time_slot=TimeSlot(b_slot),
                        )
                        st.session_state["last_booking_feedback"] = {
                            "created_cust": created_cust,
                            "customer_id": str(cust_obj.customer_id),
                            "appliance": b_appliance,
                            "date": b_date.isoformat(),
                            "slot": b_slot,
                            "created": outcome.created,
                            "duplicate": outcome.duplicate_detected,
                            "slot_full": outcome.slot_full,
                            "alternatives": list(outcome.available_alternatives),
                            "message": outcome.message,
                        }
                st.rerun()
            except ValueError as exc:
                st.error(f"Validation error: {exc}")
            finally:
                engine.dispose()

        fb = st.session_state.get("last_booking_feedback")
        if fb:
            if fb["created"]:
                st.success(fb["message"])
            elif fb["duplicate"]:
                st.warning(fb["message"])
            elif fb["slot_full"]:
                st.warning(
                    f"{fb['message']} Available alternatives: "
                    f"{', '.join(fb['alternatives']) or 'None'}"
                )
                if st.button("Add Customer to Waiting List for This Slot"):
                    engine = create_postgres_engine(settings.database_url)
                    factory = create_session_factory(engine)
                    try:
                        with get_db_session(factory) as session:
                            entry, added = BookingService(session).add_to_waiting_list(
                                customer_id=uuid.UUID(fb["customer_id"]),
                                appliance_type=fb["appliance"],
                                preferred_date=date.fromisoformat(fb["date"]),
                                preferred_time_slot=TimeSlot(fb["slot"]),
                                priority=WaitingListPriority.MEDIUM,
                            )
                            st.success(
                                "Added to waiting list."
                                if added
                                else "Customer is already on the waiting list for this slot."
                            )
                    finally:
                        engine.dispose()

    with tab_bookings:
        st.subheader("Bookings & Technician Schedule")
        available_dates = sorted({v.scheduled_date.isoformat() for v in scoped_visits})
        if available_dates:
            st.caption(f"Dates with bookings in current view: {', '.join(available_dates)}")

        col_f1, col_f2 = st.columns([2, 1])
        sched_date = col_f1.date_input("Filter by Date", value=data["tomorrow"], key="sched_date_pick")
        show_all_dates = col_f2.checkbox("Show All Dates", value=False, key="sched_all_dates")

        scoped_for_date = (
            scoped_visits
            if show_all_dates
            else [v for v in scoped_visits if v.scheduled_date == sched_date]
        )

        active_rows = [
            {
                "Customer": v.customer.name,
                "Appliance": v.appliance_type,
                "Date": v.scheduled_date.isoformat(),
                "Slot": v.final_schedule.time_slot if v.final_schedule else v.original_time_slot,
                "Technician": (
                    v.final_schedule.technician.name
                    if v.final_schedule and v.final_schedule.technician
                    else "Unassigned"
                ),
                "Status": v.status,
                "Source": "Benchmark Mock" if is_seeded_mock_visit(v.visit_id) else "User-Created",
                "Visit ID": str(v.visit_id)[:8],
            }
            for v in scoped_for_date
            if v.status != VisitStatus.CANCELLED.value
        ]
        cancelled_rows = [
            {
                "Customer": v.customer.name,
                "Appliance": v.appliance_type,
                "Date": v.scheduled_date.isoformat(),
                "Original Slot": v.original_time_slot,
                "Status": v.status,
                "Source": "Benchmark Mock" if is_seeded_mock_visit(v.visit_id) else "User-Created",
                "Visit ID": str(v.visit_id)[:8],
            }
            for v in scoped_for_date
            if v.status == VisitStatus.CANCELLED.value
        ]

        st.markdown("#### Active Bookings")
        if active_rows:
            st.dataframe(pd.DataFrame(active_rows), use_container_width=True, hide_index=True)
        else:
            st.info("No active bookings for this date/scope.")
        st.markdown("#### Cancelled Bookings")
        if cancelled_rows:
            st.dataframe(pd.DataFrame(cancelled_rows), use_container_width=True, hide_index=True)
        else:
            st.info("No cancelled bookings for this date/scope.")

        with st.expander("Database Provenance & Duplicate Audit (Read-Only)", expanded=False):
            st.json(data["audit"])

    with tab_avail:
        st.subheader("Technician Availability Matrix")
        st.caption(
            "Read-only capacity across all persisted allocations (including demo benchmark bookings)."
        )
        avail_date = st.date_input(
            "Availability Date", value=data["tomorrow"], key="avail_date_pick"
        )

        _eng_av = create_postgres_engine(settings.database_url)
        try:
            with get_db_session(create_session_factory(_eng_av)) as _s_av:
                matrix = SchedulingService(_s_av).get_availability_matrix(avail_date)
        finally:
            _eng_av.dispose()

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Available Slots", matrix.available_count)
        m2.metric("Booked Slots", matrix.booked_count)
        m3.metric("Unavailable Slots", matrix.unavailable_count)
        m4.metric("Total Capacity", matrix.total_slots)

        st.markdown(
            "<div style='display:flex;gap:1rem;flex-wrap:wrap;margin:0.25rem 0 0.75rem 0;font-size:0.85rem;'>"
            "<span style='background:#CCFBF1;color:#115E59;padding:2px 10px;border-radius:12px;'>Available</span>"
            "<span style='background:#E0F2FE;color:#075985;padding:2px 10px;border-radius:12px;'>Booked</span>"
            "<span style='background:#F1F5F9;color:#475569;padding:2px 10px;border-radius:12px;'>Unavailable</span>"
            "</div>",
            unsafe_allow_html=True,
        )

        if not matrix.rows:
            st.info("No technicians found.")
        else:
            matrix_records: list[dict[str, str]] = []
            for row in matrix.rows:
                rec: dict[str, str] = {
                    "Technician": row.technician_name,
                    "Specializations": ", ".join(row.specialization),
                    "Status": row.operational_status.replace("_", " ").title(),
                }
                for slot_str in VALID_TIME_SLOTS:
                    rec[slot_str] = row.cells[slot_str].display_text
                matrix_records.append(rec)

            df_matrix = pd.DataFrame(matrix_records)

            def _style_slot_cell(val: object) -> str:
                text = str(val)
                if text == "Available":
                    return "background-color: #CCFBF1; color: #115E59; font-weight: 600;"
                if text.startswith("Booked"):
                    return "background-color: #E0F2FE; color: #075985;"
                if text.startswith("Unavailable"):
                    return "background-color: #F1F5F9; color: #475569;"
                return ""

            styled_matrix = df_matrix.style.map(
                _style_slot_cell, subset=list(VALID_TIME_SLOTS)
            )
            st.dataframe(styled_matrix, use_container_width=True, hide_index=True)

    with tab_wait:
        sub_wait, sub_handoff = st.tabs(["Waiting List", "Human Handoff Queue"])

        with sub_wait:
            st.subheader("Waiting List")
            if not data["waiting"]:
                st.info("No customers are currently on the waiting list.")
            else:
                wf1, wf2, wf3 = st.columns(3)
                w_status_filter = wf1.selectbox(
                    "Status Filter",
                    ["All", "waiting", "allocated", "cancelled", "expired"],
                    key="wait_status_filter",
                )
                w_priority_filter = wf2.selectbox(
                    "Priority Filter",
                    ["All", "high", "medium", "low"],
                    key="wait_priority_filter",
                )
                w_sort_by = wf3.selectbox(
                    "Sort By",
                    ["Priority (High → Low)", "Requested Date", "Created Time"],
                    key="wait_sort_by",
                )

                prio_order = {"high": 1, "medium": 2, "low": 3}
                filtered_wait = [
                    w
                    for w in data["waiting"]
                    if (w_status_filter == "All" or w.status == w_status_filter)
                    and (w_priority_filter == "All" or w.priority == w_priority_filter)
                ]
                if w_sort_by == "Priority (High → Low)":
                    filtered_wait.sort(key=lambda w: (prio_order.get(w.priority, 9), w.created_at))
                elif w_sort_by == "Requested Date":
                    filtered_wait.sort(key=lambda w: (w.preferred_date, w.preferred_time_slot))
                else:
                    filtered_wait.sort(key=lambda w: w.created_at, reverse=True)

                if not filtered_wait:
                    st.info("No waiting-list entries match the selected filters.")
                else:
                    wait_rows = [
                        {
                            "Customer": w.customer.name,
                            "Appliance": w.appliance_type,
                            "Requested Date": w.preferred_date.isoformat(),
                            "Preferred Slot": w.preferred_time_slot,
                            "Priority": w.priority.title(),
                            "Status": w.status.title(),
                        }
                        for w in filtered_wait
                    ]
                    st.dataframe(pd.DataFrame(wait_rows), use_container_width=True, hide_index=True)
                    with st.expander("Waiting List Reference IDs (Optional)", expanded=False):
                        st.dataframe(
                            pd.DataFrame(
                                [
                                    {
                                        "Customer": w.customer.name,
                                        "Waiting ID": str(w.waiting_id),
                                        "Customer ID": str(w.customer_id),
                                    }
                                    for w in filtered_wait
                                ]
                            ),
                            use_container_width=True,
                            hide_index=True,
                        )

        with sub_handoff:
            st.subheader("Human Handoff Queue")
            st.caption("Escalated cases ordered newest first from audit logs (no invented resolution statuses).")
            visit_lookup: dict[str, Visit] = {str(v.visit_id): v for v in data["visits"]}
            if not data["handoff_logs"]:
                st.info("No human handoffs logged yet.")
            else:
                for idx, log in enumerate(data["handoff_logs"]):
                    vid_str = str(log.get("visit_id") or "")
                    matched_visit = visit_lookup.get(vid_str)
                    if matched_visit is not None:
                        title_label = (
                            f"{matched_visit.customer.name} — {matched_visit.appliance_type} "
                            f"({matched_visit.scheduled_date.isoformat()} · {matched_visit.original_time_slot})"
                        )
                    else:
                        title_label = f"Visit {vid_str[:8] or 'Unknown'}"

                    raw_ts = log.get("timestamp")
                    ts_display = "N/A"
                    if isinstance(raw_ts, str):
                        try:
                            ts_display = (
                                datetime.fromisoformat(raw_ts)
                                .astimezone(APP_TIMEZONE)
                                .strftime("%Y-%m-%d %H:%M IST")
                            )
                        except ValueError:
                            ts_display = raw_ts
                    elif isinstance(raw_ts, datetime):
                        ts_display = raw_ts.astimezone(APP_TIMEZONE).strftime("%Y-%m-%d %H:%M IST")

                    with st.container(border=True):
                        hc1, hc2, hc3, hc4 = st.columns([2.2, 1.3, 1.2, 1.2])
                        hc1.markdown(f"**{title_label}**")
                        hc2.markdown(f"**Time:** {ts_display}")
                        hc3.markdown(f"**Agent:** {log.get('agent_name') or 'N/A'}")
                        hc4.markdown(f"**Action:** `{log.get('action') or 'human_handoff'}`")
                        st.write(log.get("decision_reason") or "Escalated for human review.")
                        if vid_str:
                            st.caption(f"Visit Reference: {vid_str}")


if __name__ == "__main__":
    main()
