# Phase 2: LangGraph Workflow & Scenario Examples

## 1. LangGraph State & Transitions

```mermaid
flowchart TD
    START --> PG["preflight_guard (do_not_call / terminal check)"]
    PG -->|"blocked_do_not_call / already_terminal"| FIN["finalize_terminal"]
    PG -->|"DB error"| ERR["persistence_error_node"]
    PG -->|"ready"| CALL["calling_node (1=Confirm, 2=Cancel, 3=Reschedule)"]

    CALL -->|"no_answer / invalid_key (attempts < 3)"| CALL
    CALL -->|"no_answer (bounded)"| FIN
    CALL -->|"invalid_key (max attempts) or urgent"| HND["human_handoff_node"]
    CALL -->|"opt_out (EN/HI)"| OPT["opt_out_node (do_not_call=True, visit kept)"]
    CALL -->|"faq_request"| FAQ["faq_handoff_node (Phase 4 placeholder)"]
    CALL -->|"cancel"| DEC["prepare_decision_intent (Phase 3 Stub)"]
    CALL -->|"confirm / reschedule"| DET["detail_node (EN/HI Pydantic extraction)"]

    DET -->|"urgent_safety"| HND
    DET -->|"opt_out"| OPT
    DET -->|"faq_request"| FAQ
    DET -->|"contradiction / vague_time / missing / malformed (retries < 2)"| DET
    DET -->|"max clarifications reached"| HND
    DET -->|"all details valid"| DEC
```

---

## 2. Example 1 — Completed Scenario (English Confirm)

- **Input Turns:**
  1. `"1"` (Confirm)
  2. `"AC blowing warm air near Indiranagar Metro, 09:00-11:00"`
- **Result:**
  - `terminal_status`: `"confirm_intent_ready"`
  - `collected_details`: `{"appliance_issue": "AC blowing warm air", "landmark": "Near Indiranagar Metro", "preferred_time_slot": "09:00-11:00"}`
  - `decision_handoff_payload`: `{"handed_off_to": "Phase3DecisionAgent", "pending_intent": "confirm", "scheduling_completed": false}`
  - **Persistence:** `call_responses` row logged in PostgreSQL; `extracted_details`, `call_transcripts`, and `agent_decision_logs` saved in MongoDB.

---

## 3. Example 2 — Failed / Escalated Scenario (Contradiction & Bounded Retry)

- **Input Turns:**
  1. `"1"` (Confirm)
  2. `"Actually, I will not be home"` (Contradiction)
  3. `"Not sure"` (Still contradictory after `max_clarification_attempts=2`)
- **Result:**
  - `terminal_status`: `"human_handoff"`
  - `human_handoff_required`: `true`
  - `visit.status` updated to `"human_handoff"` in PostgreSQL (never silently confirmed); concise redacted reason logged in `agent_decision_logs`.
