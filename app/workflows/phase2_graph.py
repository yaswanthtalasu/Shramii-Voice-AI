"""Phase 2 LangGraph workflow for Calling Agent + Detail Agent text simulation."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.calling_agent import build_outgoing_prompt, classify_calling_turn
from app.agents.detail_agent import (
    build_detail_prompt,
    compute_missing_fields,
    run_detail_extraction,
)
from app.constants import (
    APP_TIMEZONE,
    CallResponseStatus,
    ConversationStatus,
    Language,
    TimeSlot,
    UrgencyLevel,
    VisitStatus,
)
from app.schemas.mongodb import (
    AgentDecisionLogDocument,
    CallTranscriptDocument,
    ConversationTimestamps,
    ExtractedDetailsDocument,
    TranscriptMessage,
)
from app.schemas.postgres import CallResponseCreate
from app.services.logging_utils import redact_secrets
from app.services.ports import (
    DecisionSchedulingPort,
    DetailExtractorLLM,
    FutureFAQPort,
    MongoPort,
    Phase3DecisionStub,
    Phase4FAQPlaceholder,
    PostgresPort,
)


class ConversationState(TypedDict, total=False):
    """Shared typed state across the Phase 2/3 LangGraph workflow."""

    run_id: str
    conversation_id: str
    visit_id: str
    customer_id: str
    customer_name: str
    appliance_type: str
    scheduled_date: str
    original_time_slot: str
    language: str

    customer_inputs: list[str]
    turn_index: int
    processed_turn_ids: list[str]
    interactive_mode: bool
    current_stage: str
    awaiting_input: bool
    simulate_no_answer: bool

    call_attempts: int
    max_call_attempts: int
    clarification_attempts: int
    max_clarification_attempts: int

    calling_intent: str | None
    pending_decision_intent: str | None
    collected_details: dict[str, Any]
    messages: list[dict[str, str]]
    agent_prompt: str

    terminal_status: str | None
    decision_reason: str
    human_handoff_required: bool
    decision_handoff_payload: dict[str, Any] | None
    audit_reconciliation_pending: bool
    audit_reconciliation_record: dict[str, Any] | None
    error_message: str | None
    _route: str
    _faq_return_node: str


def _ist_now() -> datetime:
    return datetime.now(APP_TIMEZONE)


def _append_message(
    messages: list[dict[str, str]], role: str, content: str
) -> list[dict[str, str]]:
    return [
        *messages,
        {
            "role": role,
            "content": content,
            "timestamp": _ist_now().isoformat(),
        },
    ]


def _persist_mongo_audit(
    mongo_repo: MongoPort,
    state: ConversationState,
    *,
    agent_name: str,
    action: str,
    conv_status: ConversationStatus,
) -> None:
    """Persist transcript and redacted decision log to MongoDB."""
    reason = redact_secrets(state.get("decision_reason", ""))
    error_details = (
        redact_secrets(state["error_message"]) if state.get("error_message") else None
    )
    lang = (
        Language.HINDI
        if state.get("language") == Language.HINDI.value
        else Language.ENGLISH
    )

    transcript_msgs = [
        TranscriptMessage(
            role=m["role"],
            content=redact_secrets(m["content"]),
            timestamp=datetime.fromisoformat(m["timestamp"]),
        )
        for m in state.get("messages", [])
    ]
    mongo_repo.upsert_call_transcript(
        CallTranscriptDocument(
            conversation_id=state["conversation_id"],
            visit_id=state["visit_id"],
            customer_id=state["customer_id"],
            language=lang,
            messages=transcript_msgs,
            timestamps=ConversationTimestamps(ended_at=_ist_now()),
            conversation_status=conv_status,
        )
    )
    mongo_repo.insert_decision_log(
        AgentDecisionLogDocument(
            visit_id=state["visit_id"],
            agent_name=agent_name,
            action=action,
            decision_reason=redact_secrets(
                f"[run={state.get('run_id', 'unknown')}] {reason or 'Completed workflow step.'}"
            ),
            human_handoff_required=bool(state.get("human_handoff_required", False)),
            error_details=error_details,
        )
    )


def build_phase2_graph(
    *,
    pg_repo: PostgresPort,
    mongo_repo: MongoPort,
    detail_llm: DetailExtractorLLM,
    faq_port: FutureFAQPort | None = None,
    decision_port: DecisionSchedulingPort | None = None,
) -> Any:
    """Construct and compile the Phase 2 LangGraph state machine."""
    active_faq_port = faq_port or Phase4FAQPlaceholder()
    active_decision_port = decision_port or Phase3DecisionStub()

    def _get_available_slots_for_state(state: ConversationState) -> list[str] | None:
        sched = getattr(active_decision_port, "scheduling", None)
        if sched is None:
            return None
        try:
            target_d = datetime.fromisoformat(state["scheduled_date"]).date()
            return sched.list_alternative_slots(
                appliance_type=state["appliance_type"],
                target_date=target_d,
            )
        except Exception:
            return None

    def preflight_guard(state: ConversationState) -> ConversationState:
        run_id = state.get("run_id") or f"run-{uuid.uuid4().hex[:12]}"
        interactive = bool(state.get("interactive_mode", False))
        stage = state.get("current_stage", "init")

        try:
            customer = pg_repo.get_customer(uuid.UUID(state["customer_id"]))
            visit = pg_repo.get_visit(uuid.UUID(state["visit_id"]))
        except Exception as exc:
            return {
                "run_id": run_id,
                "awaiting_input": False,
                "current_stage": "terminal",
                "terminal_status": "persistence_error",
                "error_message": redact_secrets(f"Database read failed: {exc}"),
                "decision_reason": "Preflight DB read failed; aborted without pretending success.",
                "_route": "persistence_error",
            }

        if customer is None or visit is None:
            return {
                "run_id": run_id,
                "awaiting_input": False,
                "current_stage": "terminal",
                "terminal_status": "persistence_error",
                "error_message": "Customer or Visit record not found in PostgreSQL.",
                "decision_reason": "Missing customer/visit record in PostgreSQL.",
                "_route": "persistence_error",
            }

        if getattr(customer, "do_not_call", False):
            return {
                "run_id": run_id,
                "awaiting_input": False,
                "current_stage": "terminal",
                "terminal_status": "blocked_do_not_call",
                "decision_reason": "Customer has do_not_call=True; outgoing call blocked.",
                "_route": "finalize_terminal",
            }

        visit_status = getattr(visit, "status", "")
        if visit_status in {VisitStatus.CANCELLED.value, VisitStatus.COMPLETED.value}:
            return {
                "run_id": run_id,
                "awaiting_input": False,
                "current_stage": "terminal",
                "terminal_status": "already_terminal",
                "decision_reason": f"Visit already in terminal status '{visit_status}'; skipped.",
                "_route": "finalize_terminal",
            }

        # Resume existing interactive session without duplicating the initial greeting
        if interactive and stage in {"calling", "detail"}:
            return {
                "run_id": run_id,
                "_route": stage,
            }

        prompt = build_outgoing_prompt(
            customer_name=state["customer_name"],
            appliance_type=state["appliance_type"],
            scheduled_date=state["scheduled_date"],
            original_time_slot=state["original_time_slot"],
            language=state.get("language", "en"),
        )
        messages = _append_message(state.get("messages", []), "agent", prompt)
        if interactive and not state.get("customer_inputs") and not state.get("simulate_no_answer"):
            return {
                "run_id": run_id,
                "agent_prompt": prompt,
                "messages": messages,
                "current_stage": "calling",
                "awaiting_input": True,
                "_route": "pause",
            }

        return {
            "run_id": run_id,
            "agent_prompt": prompt,
            "messages": messages,
            "current_stage": "calling",
            "_route": "calling",
        }

    def calling_node(state: ConversationState) -> ConversationState:
        interactive = bool(state.get("interactive_mode", False))
        sim_no_answer = bool(state.get("simulate_no_answer", False))
        inputs = state.get("customer_inputs", [])
        idx = state.get("turn_index", 0)
        processed = list(state.get("processed_turn_ids", []))
        turn_id = f"{state['conversation_id']}:turn:{idx}"

        if interactive and idx >= len(inputs) and not sim_no_answer:
            return {
                "current_stage": "calling",
                "awaiting_input": True,
                "simulate_no_answer": False,
                "_route": "pause",
            }

        if turn_id in processed:
            return {
                "decision_reason": f"Duplicate turn '{turn_id}' ignored; no duplicate write.",
                "awaiting_input": interactive and not bool(state.get("terminal_status")),
                "_route": "pause" if interactive else "finalize_terminal",
            }

        raw_input = "" if sim_no_answer else (inputs[idx] if idx < len(inputs) else "")
        processed.append(turn_id)
        messages = state.get("messages", [])
        if raw_input:
            messages = _append_message(messages, "customer", raw_input)
        elif sim_no_answer:
            messages = _append_message(messages, "customer", "[No Answer]")

        classification = classify_calling_turn(raw_input)
        attempts = state.get("call_attempts", 0) + 1
        max_attempts = state.get("max_call_attempts", 3)

        status_map = {
            "confirm": CallResponseStatus.CONFIRMED,
            "cancel": CallResponseStatus.CANCELLED,
            "reschedule": CallResponseStatus.RESCHEDULE_REQUESTED,
            "no_answer": CallResponseStatus.NO_ANSWER,
            "opt_out": CallResponseStatus.OPT_OUT,
            "invalid_key": CallResponseStatus.CLARIFICATION_REQUIRED,
            "urgent_escalation": CallResponseStatus.HUMAN_HANDOFF,
            "faq_request": CallResponseStatus.CLARIFICATION_REQUIRED,
        }
        try:
            pg_repo.log_call_response(
                CallResponseCreate(
                    visit_id=uuid.UUID(state["visit_id"]),
                    response=raw_input or "[NO_ANSWER]",
                    response_status=status_map[classification.intent],
                    attempt_number=attempts,
                )
            )
        except Exception as exc:
            return {
                "turn_index": idx + 1,
                "processed_turn_ids": processed,
                "call_attempts": attempts,
                "messages": messages,
                "terminal_status": "persistence_error",
                "error_message": redact_secrets(f"Failed to persist call response: {exc}"),
                "decision_reason": "PostgreSQL call_responses write failed.",
                "_route": "persistence_error",
            }

        base_update: ConversationState = {
            "turn_index": idx + 1,
            "processed_turn_ids": processed,
            "call_attempts": attempts,
            "calling_intent": classification.intent,
            "messages": messages,
            "decision_reason": classification.reason,
            "simulate_no_answer": False,
        }

        if classification.intent == "urgent_escalation":
            return {**base_update, "current_stage": "terminal", "awaiting_input": False, "_route": "human_handoff"}
        if classification.intent == "opt_out":
            return {**base_update, "current_stage": "terminal", "awaiting_input": False, "_route": "opt_out"}
        if classification.intent == "faq_request":
            return {**base_update, "_faq_return_node": "calling", "_route": "faq_handoff"}
        if classification.intent == "cancel":
            return {
                **base_update,
                "pending_decision_intent": "cancel",
                "terminal_status": "cancel_intent_ready",
                "current_stage": "terminal",
                "awaiting_input": False,
                "_route": "prepare_decision",
            }
        if classification.intent in {"confirm", "reschedule"}:
            missing = compute_missing_fields(state.get("collected_details", {}))
            avail = _get_available_slots_for_state(state)
            if classification.intent == "confirm" and state.get("original_time_slot"):
                # Keep original slot eligible when confirming existing appointment
                orig = state["original_time_slot"]
                if avail is not None and orig not in avail:
                    avail = [orig, *avail]
            follow_up = build_detail_prompt(
                missing_fields=missing,
                language=state.get("language", "en"),
                available_slots=avail,
                scheduled_date=state.get("scheduled_date"),
            )
            detail_msgs = _append_message(messages, "agent", follow_up)
            if interactive and idx + 1 >= len(inputs):
                return {
                    **base_update,
                    "pending_decision_intent": classification.intent,
                    "agent_prompt": follow_up,
                    "messages": detail_msgs,
                    "current_stage": "detail",
                    "awaiting_input": True,
                    "_route": "pause",
                }
            return {
                **base_update,
                "pending_decision_intent": classification.intent,
                "agent_prompt": follow_up,
                "messages": detail_msgs,
                "current_stage": "detail",
                "_route": "detail",
            }

        # no_answer or invalid_key: bounded retry
        if attempts >= max_attempts:
            if classification.intent == "no_answer":
                try:
                    pg_repo.update_visit_status(
                        uuid.UUID(state["visit_id"]), VisitStatus.NO_ANSWER
                    )
                except Exception as exc:
                    return {
                        **base_update,
                        "terminal_status": "persistence_error",
                        "error_message": redact_secrets(f"Visit update failed: {exc}"),
                        "_route": "persistence_error",
                    }
                return {
                    **base_update,
                    "terminal_status": "no_answer",
                    "current_stage": "terminal",
                    "awaiting_input": False,
                    "decision_reason": "Max no-answer attempts reached; visit preserved (not cancelled).",
                    "_route": "finalize_terminal",
                }
            return {
                **base_update,
                "current_stage": "terminal",
                "awaiting_input": False,
                "decision_reason": "Max invalid-key attempts reached; escalating to human.",
                "_route": "human_handoff",
            }

        # Interactive mode: pause cleanly for next user reply (or retry)
        if interactive and idx + 1 >= len(inputs):
            if classification.intent == "no_answer":
                try:
                    pg_repo.update_visit_status(
                        uuid.UUID(state["visit_id"]), VisitStatus.NO_ANSWER
                    )
                except Exception as exc:
                    return {
                        **base_update,
                        "terminal_status": "persistence_error",
                        "error_message": redact_secrets(f"Visit update failed: {exc}"),
                        "_route": "persistence_error",
                    }
                no_ans_msg = (
                    f"No answer recorded (attempt {attempts}/{max_attempts}); visit preserved. "
                    "You can retry or reply 1 (Confirm), 2 (Cancel), or 3 (Reschedule)."
                )
                return {
                    **base_update,
                    "agent_prompt": no_ans_msg,
                    "messages": _append_message(messages, "agent", no_ans_msg),
                    "decision_reason": f"No answer recorded (attempt {attempts}/{max_attempts}); visit preserved.",
                    "current_stage": "calling",
                    "awaiting_input": True,
                    "_route": "pause",
                }

            retry_prompt = (
                "Kripya 1 (Confirm), 2 (Cancel), ya 3 (Reschedule) chunein."
                if state.get("language") == "hi"
                else "Invalid input. Please reply 1 (Confirm), 2 (Cancel), or 3 (Reschedule)."
            )
            return {
                **base_update,
                "agent_prompt": retry_prompt,
                "messages": _append_message(messages, "agent", retry_prompt),
                "current_stage": "calling",
                "awaiting_input": True,
                "_route": "pause",
            }

        # If more simulated inputs exist, retry calling; otherwise terminate as no_answer
        if idx + 1 < len(inputs):
            retry_prompt = (
                "Kripya 1 (Confirm), 2 (Cancel), ya 3 (Reschedule) chunein."
                if state.get("language") == "hi"
                else "Invalid input. Please reply 1 (Confirm), 2 (Cancel), or 3 (Reschedule)."
            )
            return {
                **base_update,
                "agent_prompt": retry_prompt,
                "messages": _append_message(messages, "agent", retry_prompt),
                "_route": "calling",
            }

        if classification.intent == "no_answer":
            try:
                pg_repo.update_visit_status(
                    uuid.UUID(state["visit_id"]), VisitStatus.NO_ANSWER
                )
            except Exception as exc:
                return {
                    **base_update,
                    "terminal_status": "persistence_error",
                    "error_message": redact_secrets(f"Visit update failed: {exc}"),
                    "_route": "persistence_error",
                }
            return {
                **base_update,
                "terminal_status": "no_answer",
                "decision_reason": "No answer recorded; existing visit preserved.",
                "_route": "finalize_terminal",
            }

        return {
            **base_update,
            "decision_reason": "No further input after invalid key; escalating to human.",
            "_route": "human_handoff",
        }

    def detail_node(state: ConversationState) -> ConversationState:
        interactive = bool(state.get("interactive_mode", False))
        inputs = state.get("customer_inputs", [])
        idx = state.get("turn_index", 0)
        processed = list(state.get("processed_turn_ids", []))
        turn_id = f"{state['conversation_id']}:turn:{idx}"

        if idx >= len(inputs):
            if interactive:
                return {
                    "current_stage": "detail",
                    "awaiting_input": True,
                    "_route": "pause",
                }
            return {
                "decision_reason": "No further customer detail input; escalating to human.",
                "_route": "human_handoff",
            }
        if turn_id in processed:
            return {
                "decision_reason": f"Duplicate turn '{turn_id}' ignored in Detail Agent.",
                "awaiting_input": interactive and not bool(state.get("terminal_status")),
                "_route": "pause" if interactive else "finalize_terminal",
            }

        raw_input = inputs[idx]
        processed.append(turn_id)
        messages = _append_message(state.get("messages", []), "customer", raw_input)
        details = dict(state.get("collected_details", {}))
        clarifications = state.get("clarification_attempts", 0)
        max_clarifications = state.get("max_clarification_attempts", 2)

        extracted, err = run_detail_extraction(
            llm=detail_llm,
            customer_text=raw_input,
            language=state.get("language", "en"),
            appliance_type=state["appliance_type"],
            existing_details=details,
        )

        if err is not None or extracted is None:
            clarifications += 1
            reason = err or "Malformed extraction output."
            if clarifications >= max_clarifications:
                return {
                    "turn_index": idx + 1,
                    "processed_turn_ids": processed,
                    "clarification_attempts": clarifications,
                    "messages": messages,
                    "error_message": redact_secrets(reason),
                    "decision_reason": "Bounded clarification limit reached after malformed LLM output.",
                    "_route": "human_handoff",
                }
            prompt = build_detail_prompt(
                missing_fields=compute_missing_fields(details),
                language=state.get("language", "en"),
                clarification_reason="Sorry, I could not understand that clearly.",
            )
            return {
                "turn_index": idx + 1,
                "processed_turn_ids": processed,
                "clarification_attempts": clarifications,
                "messages": _append_message(messages, "agent", prompt),
                "agent_prompt": prompt,
                "error_message": redact_secrets(reason),
                "decision_reason": "Retrying after malformed model output.",
                "current_stage": "detail",
                "awaiting_input": interactive and idx + 1 >= len(inputs),
                "_route": "pause" if (interactive and idx + 1 >= len(inputs)) else "detail",
            }

        # Policy priority 1: Urgent / safety hazard -> immediate human handoff, no troubleshooting
        if extracted.is_urgent_safety:
            safety_msg = (
                "Suraksha ke liye hum turant aapki call technician supervisor ko transfer kar rahe hain. Kripya appliance band rakhein."
                if state.get("language") == "hi"
                else "For your safety, I am escalating this immediately to our human supervisor. Please keep the appliance switched off."
            )
            return {
                "turn_index": idx + 1,
                "processed_turn_ids": processed,
                "messages": _append_message(messages, "agent", safety_msg),
                "agent_prompt": safety_msg,
                "decision_reason": extracted.urgency_reason or "Urgent safety hazard detected.",
                "_route": "human_handoff",
            }

        # Policy priority 2: Opt-out
        if extracted.is_opt_out:
            return {
                "turn_index": idx + 1,
                "processed_turn_ids": processed,
                "messages": messages,
                "decision_reason": "Customer requested opt-out during detail collection.",
                "_route": "opt_out",
            }

        # Policy priority 3: FAQ request -> Phase 4 RAG / placeholder
        if extracted.is_faq_request:
            return {
                "turn_index": idx + 1,
                "processed_turn_ids": processed,
                "messages": messages,
                "decision_reason": f"FAQ request routed ({extracted.faq_topic or 'general'}).",
                "_faq_return_node": "detail",
                "_route": "faq_handoff",
            }

        # Merge only explicitly extracted non-null facts (never overwrite with None)
        if extracted.appliance_issue:
            details["appliance_issue"] = extracted.appliance_issue
        if extracted.landmark:
            details["landmark"] = extracted.landmark
        if extracted.preferred_time_slot is not None and not extracted.is_vague_time:
            details["preferred_time_slot"] = extracted.preferred_time_slot.value

        # Policy priority 4: Contradiction or vague time -> clarification, never silent confirm
        if extracted.is_contradiction or extracted.is_vague_time:
            clarifications += 1
            if clarifications >= max_clarifications:
                return {
                    "turn_index": idx + 1,
                    "processed_turn_ids": processed,
                    "clarification_attempts": clarifications,
                    "collected_details": details,
                    "messages": messages,
                    "decision_reason": (
                        extracted.contradiction_reason
                        or "Clarification limit reached for vague/contradictory response."
                    ),
                    "_route": "human_handoff",
                }
            clarification_msg = (
                "You mentioned a schedule conflict. Would you like to reschedule or pick a specific slot?"
                if extracted.is_contradiction
                else f"'{extracted.vague_time_phrase or 'That time'}' is not an exact slot."
            )
            prompt = build_detail_prompt(
                missing_fields=compute_missing_fields(details),
                language=state.get("language", "en"),
                clarification_reason=clarification_msg,
            )
            return {
                "turn_index": idx + 1,
                "processed_turn_ids": processed,
                "clarification_attempts": clarifications,
                "collected_details": details,
                "messages": _append_message(messages, "agent", prompt),
                "agent_prompt": prompt,
                "decision_reason": "Clarification requested for contradiction or vague time.",
                "current_stage": "detail",
                "awaiting_input": interactive and idx + 1 >= len(inputs),
                "_route": "pause" if (interactive and idx + 1 >= len(inputs)) else "detail",
            }

        missing = compute_missing_fields(details)
        if missing:
            clarifications += 1
            if clarifications >= max_clarifications:
                return {
                    "turn_index": idx + 1,
                    "processed_turn_ids": processed,
                    "clarification_attempts": clarifications,
                    "collected_details": details,
                    "messages": messages,
                    "decision_reason": f"Missing fields after max clarifications: {missing}",
                    "_route": "human_handoff",
                }
            prompt = build_detail_prompt(
                missing_fields=missing,
                language=state.get("language", "en"),
            )
            return {
                "turn_index": idx + 1,
                "processed_turn_ids": processed,
                "clarification_attempts": clarifications,
                "collected_details": details,
                "messages": _append_message(messages, "agent", prompt),
                "agent_prompt": prompt,
                "decision_reason": f"Requesting missing fields: {missing}",
                "current_stage": "detail",
                "awaiting_input": interactive and idx + 1 >= len(inputs),
                "_route": "pause" if (interactive and idx + 1 >= len(inputs)) else "detail",
            }

        # All required fields explicitly collected -> persist to MongoDB and hand off to Phase 3 stub
        try:
            mongo_repo.upsert_extracted_details(
                ExtractedDetailsDocument(
                    visit_id=state["visit_id"],
                    appliance=state["appliance_type"],
                    problem_description=details["appliance_issue"],
                    landmark=details["landmark"],
                    preferred_time_slot=TimeSlot(details["preferred_time_slot"]),
                    urgency=UrgencyLevel.MEDIUM,
                    missing_fields=[],
                )
            )
        except Exception as exc:
            return {
                "turn_index": idx + 1,
                "processed_turn_ids": processed,
                "collected_details": details,
                "messages": messages,
                "terminal_status": "persistence_error",
                "error_message": redact_secrets(f"MongoDB extracted_details write failed: {exc}"),
                "decision_reason": "MongoDB persistence failed.",
                "_route": "persistence_error",
            }

        intent = state.get("pending_decision_intent") or "confirm"
        terminal = (
            "reschedule_intent_ready"
            if intent == "reschedule"
            else "confirm_intent_ready"
        )
        return {
            "turn_index": idx + 1,
            "processed_turn_ids": processed,
            "collected_details": details,
            "messages": messages,
            "terminal_status": terminal,
            "decision_reason": f"All details collected; ready for Phase 3 Decision Agent ({intent}).",
            "_route": "prepare_decision",
        }

    def opt_out_node(state: ConversationState) -> ConversationState:
        try:
            pg_repo.mark_do_not_call(uuid.UUID(state["customer_id"]))
        except Exception as exc:
            return {
                "terminal_status": "persistence_error",
                "error_message": redact_secrets(f"Failed to persist do_not_call: {exc}"),
                "_route": "persistence_error",
            }

        ack = (
            "Aapka number do-not-call list mein daal diya gaya hai. Aapki booking cancel nahi ki gayi hai."
            if state.get("language") == "hi"
            else "You have been added to our do-not-call list. Your existing appointment has not been cancelled."
        )
        updated: ConversationState = {
            **state,
            "messages": _append_message(state.get("messages", []), "agent", ack),
            "agent_prompt": ack,
            "terminal_status": "opt_out_recorded",
            "decision_reason": "Opt-out persisted (do_not_call=True) without cancelling visit.",
        }
        try:
            _persist_mongo_audit(
                mongo_repo,
                updated,
                agent_name="CallingAgent",
                action="opt_out_recorded",
                conv_status=ConversationStatus.COMPLETED,
            )
        except Exception as exc:
            updated["terminal_status"] = "persistence_error"
            updated["error_message"] = redact_secrets(f"MongoDB audit failed: {exc}")
        return updated

    def faq_handoff_node(state: ConversationState) -> ConversationState:
        last_customer = next(
            (m["content"] for m in reversed(state.get("messages", [])) if m["role"] == "customer"),
            "",
        )
        lang = state.get("language", "en")
        answered = False
        if hasattr(active_faq_port, "answer_question"):
            faq_res = active_faq_port.answer_question(question=last_customer, language=lang)
            reply = faq_res.answer
            answered = bool(faq_res.answered and not faq_res.requires_human_handoff)
        else:
            reply = active_faq_port.route_faq(
                visit_id=state["visit_id"],
                question=last_customer,
                language=lang,
            )

        messages = _append_message(state.get("messages", []), "agent", reply)
        inputs = state.get("customer_inputs", [])
        idx = state.get("turn_index", 0)
        return_node = state.get("_faq_return_node", "calling")

        # Resume conversation context when FAQ is answerable
        if answered:
            if idx < len(inputs):
                return {
                    **state,
                    "messages": messages,
                    "agent_prompt": reply,
                    "decision_reason": "Answered in-scope FAQ with citation; resumed workflow.",
                    "_route": return_node,
                }
            if state.get("interactive_mode"):
                return {
                    **state,
                    "messages": messages,
                    "agent_prompt": reply,
                    "current_stage": return_node,
                    "awaiting_input": True,
                    "decision_reason": "Answered in-scope FAQ with citation; awaiting customer follow-up.",
                    "_route": "pause",
                }

        updated: ConversationState = {
            **state,
            "messages": messages,
            "agent_prompt": reply,
            "terminal_status": "faq_answered" if answered else "faq_handoff",
            "human_handoff_required": not answered,
            "_route": "end",
        }
        try:
            _persist_mongo_audit(
                mongo_repo,
                updated,
                agent_name="FAQRAG" if answered else "DetailAgent",
                action="faq_answered" if answered else "faq_handoff",
                conv_status=(
                    ConversationStatus.COMPLETED
                    if answered
                    else ConversationStatus.HUMAN_HANDOFF
                ),
            )
        except Exception as exc:
            updated["audit_reconciliation_pending"] = True
            updated["error_message"] = redact_secrets(f"MongoDB audit failed: {exc}")
        return updated

    def human_handoff_node(state: ConversationState) -> ConversationState:
        try:
            pg_repo.update_visit_status(
                uuid.UUID(state["visit_id"]), VisitStatus.HUMAN_HANDOFF
            )
        except Exception as exc:
            return {
                **state,
                "terminal_status": "persistence_error",
                "error_message": redact_secrets(f"Failed to flag human_handoff: {exc}"),
            }

        updated: ConversationState = {
            **state,
            "terminal_status": "human_handoff",
            "human_handoff_required": True,
        }
        try:
            _persist_mongo_audit(
                mongo_repo,
                updated,
                agent_name="DetailAgent",
                action="human_handoff",
                conv_status=ConversationStatus.HUMAN_HANDOFF,
            )
        except Exception as exc:
            updated["terminal_status"] = "persistence_error"
            updated["error_message"] = redact_secrets(f"MongoDB audit failed: {exc}")
        return updated

    def prepare_decision_intent(state: ConversationState) -> ConversationState:
        intent = state.get("pending_decision_intent") or "confirm"
        run_id = state.get("run_id") or f"run-{uuid.uuid4().hex[:12]}"
        if intent == "reschedule" and isinstance(active_decision_port, Phase3DecisionStub):
            try:
                pg_repo.update_visit_status(
                    uuid.UUID(state["visit_id"]), VisitStatus.RESCHEDULE_REQUESTED
                )
            except Exception as exc:
                return {
                    **state,
                    "terminal_status": "persistence_error",
                    "error_message": redact_secrets(f"Failed to mark reschedule_requested: {exc}"),
                }

        handoff = active_decision_port.submit_intent(
            visit_id=state["visit_id"],
            intent=intent,
            extracted_details=state.get("collected_details", {}),
            reason=state.get("decision_reason", "Intent submitted to Decision Agent."),
        )
        is_stub = not handoff.get("scheduling_completed", False) and handoff.get("action") is None
        action_name = (
            (state.get("terminal_status") or f"{intent}_intent_ready")
            if is_stub
            else str(handoff.get("action") or intent)
        )
        final_terminal = (
            (state.get("terminal_status") or f"{intent}_intent_ready")
            if is_stub
            else (
                "human_handoff"
                if handoff.get("human_handoff_required")
                else str(handoff.get("action") or intent)
            )
        )
        final_reason = (
            state.get("decision_reason", "")
            if is_stub
            else str(handoff.get("reason") or state.get("decision_reason", ""))
        )
        final_handoff_flag = bool(
            handoff.get("human_handoff_required", state.get("human_handoff_required", False))
        )

        # Interactive reschedule full-slot: offer available slots or hand off if none
        if (
            state.get("interactive_mode")
            and handoff.get("action") == "offer_alternatives"
        ):
            alts = list(handoff.get("available_alternatives") or [])
            if alts and not handoff.get("human_handoff_required"):
                alt_msg = (
                    f"That slot is already full. Available slots are: {', '.join(alts)}. "
                    "Please select one of these slots."
                )
                return {
                    **state,
                    "run_id": run_id,
                    "messages": _append_message(state.get("messages", []), "agent", alt_msg),
                    "agent_prompt": alt_msg,
                    "decision_reason": str(handoff.get("reason") or ""),
                    "decision_handoff_payload": handoff,
                    "current_stage": "detail",
                    "awaiting_input": True,
                    "terminal_status": None,
                    "_route": "pause",
                }
            handoff_msg = (
                "No slots are available for your request, so this has been handed off to a human agent."
            )
            state = {
                **state,
                "messages": _append_message(state.get("messages", []), "agent", handoff_msg),
                "agent_prompt": handoff_msg,
                "human_handoff_required": True,
            }

        updated: ConversationState = {
            **state,
            "run_id": run_id,
            "terminal_status": final_terminal,
            "current_stage": "terminal",
            "awaiting_input": False,
            "decision_reason": final_reason,
            "human_handoff_required": final_handoff_flag,
            "decision_handoff_payload": handoff,
            "audit_reconciliation_pending": False,
        }

        # Persist MongoDB transcript + decision audit with bounded retry;
        # never falsely mark a committed PostgreSQL scheduling action as failed.
        last_exc: Exception | None = None
        for _ in range(2):
            try:
                _persist_mongo_audit(
                    mongo_repo,
                    updated,
                    agent_name=str(handoff.get("handed_off_to", "Phase3DecisionAgent")),
                    action=action_name,
                    conv_status=(
                        ConversationStatus.HUMAN_HANDOFF
                        if final_handoff_flag
                        else ConversationStatus.COMPLETED
                    ),
                )
                return updated
            except Exception as exc:
                last_exc = exc

        updated["audit_reconciliation_pending"] = True
        updated["audit_reconciliation_record"] = {
            "run_id": run_id,
            "visit_id": state["visit_id"],
            "action": action_name,
            "reason": redact_secrets(final_reason),
            "error": redact_secrets(str(last_exc)),
        }
        updated["error_message"] = redact_secrets(f"Post-commit MongoDB audit pending: {last_exc}")
        return updated

    def finalize_terminal(state: ConversationState) -> ConversationState:
        try:
            _persist_mongo_audit(
                mongo_repo,
                state,
                agent_name="CallingAgent",
                action=state.get("terminal_status") or "terminal",
                conv_status=(
                    ConversationStatus.NO_ANSWER
                    if state.get("terminal_status") == "no_answer"
                    else ConversationStatus.COMPLETED
                ),
            )
        except Exception as exc:
            return {
                **state,
                "terminal_status": "persistence_error",
                "error_message": redact_secrets(f"MongoDB audit failed: {exc}"),
            }
        return state

    def persistence_error_node(state: ConversationState) -> ConversationState:
        return {
            **state,
            "awaiting_input": False,
            "current_stage": "terminal",
            "terminal_status": "persistence_error",
        }

    def pause_node(state: ConversationState) -> ConversationState:
        return {
            **state,
            "awaiting_input": True,
        }

    graph = StateGraph(ConversationState)
    graph.add_node("preflight_guard", preflight_guard)
    graph.add_node("calling_node", calling_node)
    graph.add_node("detail_node", detail_node)
    graph.add_node("opt_out_node", opt_out_node)
    graph.add_node("faq_handoff_node", faq_handoff_node)
    graph.add_node("human_handoff_node", human_handoff_node)
    graph.add_node("prepare_decision_intent", prepare_decision_intent)
    graph.add_node("finalize_terminal", finalize_terminal)
    graph.add_node("persistence_error_node", persistence_error_node)
    graph.add_node("pause_node", pause_node)

    graph.add_edge(START, "preflight_guard")
    graph.add_conditional_edges(
        "preflight_guard",
        lambda s: s["_route"],
        {
            "calling": "calling_node",
            "detail": "detail_node",
            "pause": "pause_node",
            "finalize_terminal": "finalize_terminal",
            "persistence_error": "persistence_error_node",
        },
    )
    graph.add_conditional_edges(
        "calling_node",
        lambda s: s["_route"],
        {
            "calling": "calling_node",
            "detail": "detail_node",
            "pause": "pause_node",
            "opt_out": "opt_out_node",
            "faq_handoff": "faq_handoff_node",
            "human_handoff": "human_handoff_node",
            "prepare_decision": "prepare_decision_intent",
            "finalize_terminal": "finalize_terminal",
            "persistence_error": "persistence_error_node",
        },
    )
    graph.add_conditional_edges(
        "detail_node",
        lambda s: s["_route"],
        {
            "detail": "detail_node",
            "pause": "pause_node",
            "opt_out": "opt_out_node",
            "faq_handoff": "faq_handoff_node",
            "human_handoff": "human_handoff_node",
            "prepare_decision": "prepare_decision_intent",
            "finalize_terminal": "finalize_terminal",
            "persistence_error": "persistence_error_node",
        },
    )
    graph.add_edge("opt_out_node", END)
    graph.add_conditional_edges(
        "faq_handoff_node",
        lambda s: s.get("_route", "end"),
        {
            "calling": "calling_node",
            "detail": "detail_node",
            "pause": "pause_node",
            "end": END,
        },
    )
    graph.add_edge("human_handoff_node", END)
    graph.add_conditional_edges(
        "prepare_decision_intent",
        lambda s: "pause" if s.get("_route") == "pause" else "end",
        {"pause": "pause_node", "end": END},
    )
    graph.add_edge("finalize_terminal", END)
    graph.add_edge("persistence_error_node", END)
    graph.add_edge("pause_node", END)

    return graph.compile()
