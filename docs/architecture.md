# System Architecture & Database Design

## 1. Entity-Relationship Overview (PostgreSQL)

```mermaid
erDiagram
    customers ||--o{ visits : "books"
    customers ||--o{ waiting_list : "requests"
    visits ||--o{ call_responses : "logs"
    visits ||--o| final_schedule : "allocated_in"
    technicians ||--o{ final_schedule : "assigned_to"
```

### Concurrency & Anti-Double-Booking Guarantees

1. **Authoritative Allocation Table (`final_schedule`):**
   - `uq_final_schedule_tech_date_slot`: `UNIQUE (technician_id, scheduled_date, time_slot)` prevents any two visits from being booked for the same technician in the same slot, even under concurrent requests.
   - `uq_final_schedule_visit_id`: `UNIQUE (visit_id) DEFERRABLE INITIALLY DEFERRED` guarantees at most one active allocation per visit while allowing `reschedule_visit()` to **insert the new slot first** and **delete the old slot second** within the same atomic transaction.
2. **Atomic Rollback:** All schedule mutations (`allocate_slot`, `cancel_visit_and_release_slot`, `reschedule_visit`) execute inside SQLAlchemy transactions; any `IntegrityError` rolls back the entire operation.

---

## 2. Cross-Database Linking (PostgreSQL <-> MongoDB)

PostgreSQL holds the canonical transactional state; MongoDB stores rich conversational context keyed by the same UUID strings (`visit_id`, `customer_id`):

- **`call_transcripts`**: `{ conversation_id, visit_id, customer_id, language, messages[], timestamps, conversation_status }`
- **`extracted_details`**: `{ visit_id, appliance, problem_description, landmark, preferred_time_slot, urgency, missing_fields[], extraction_timestamp }`
- **`agent_decision_logs`**: `{ visit_id, agent_name, action, decision_reason, human_handoff_required, error_details, timestamp }`

---

## 3. Established Business Rules

1. **No answer** (`no_answer`) must **not** automatically cancel an appointment.
2. An **unclear or contradictory response** must transition to `clarification_required`.
3. A **cancelled appointment** (`cancelled`) releases its allocated slot in `final_schedule`.
4. **Rescheduling** must reserve a new valid slot *before* releasing the old one, within a single database transaction.
5. An **opt-out request** (`do_not_call = TRUE`) must prevent future calls without automatically cancelling the appointment.
6. **Waiting-list customers** must be eligible for the available time slot and technician specialization.
7. **Urgent or unclear cases** must be flagged for `human_handoff`.
8. Preserve **decision reasons and audit history** across `call_responses` and `agent_decision_logs`.
9. Database updates must be **safe against duplicate requests and concurrent bookings**.

---

## 4. Implemented Multi-Agent Workflow

```mermaid
flowchart LR
    V["Pending Visit (PostgreSQL)"] --> CA["1. Calling Agent (Simulated Text, EN/HI)"]
    CA -->|"FAQ"| RAG["FAISS Grounded FAQ"]
    CA -->|"Confirm / Reschedule"| DA["2. Detail Agent (Gemini + Pydantic)"]
    DA -->|"Valid Details"| DEC["3. Decision Agent (Deterministic Scheduling)"]
    DEC -->|"Confirmed"| PG1["Update visit=confirmed"]
    DEC -->|"Reschedule"| PG2["Transactional slot swap in final_schedule"]
    DEC -->|"Cancelled"| PG3["Release slot & backfill waiting_list"]
    DEC -->|"Urgent / Unclear"| HH["Flag human_handoff"]
    DEC --> MG["Log reason to MongoDB agent_decision_logs"]
```

---

## 5. Tomorrow's Schedule Grouped by Technician (SQL)

This PostgreSQL query displays tomorrow's schedule (`Asia/Kolkata`) grouped by technician:

```sql
SELECT
    t.name AS technician_name,
    t.specialization,
    fs.scheduled_date,
    JSON_AGG(
        JSON_BUILD_OBJECT(
            'time_slot', fs.time_slot,
            'visit_id', v.visit_id,
            'appliance_type', v.appliance_type,
            'visit_status', v.status,
            'customer_name', c.name,
            'phone_number', c.phone_number,
            'preferred_language', c.preferred_language
        )
        ORDER BY fs.time_slot
    ) AS assigned_visits
FROM final_schedule fs
JOIN technicians t ON t.technician_id = fs.technician_id
JOIN visits v ON v.visit_id = fs.visit_id
JOIN customers c ON c.customer_id = v.customer_id
WHERE fs.scheduled_date = ((NOW() AT TIME ZONE 'Asia/Kolkata')::date + INTERVAL '1 day')::date
GROUP BY t.technician_id, t.name, t.specialization, fs.scheduled_date
ORDER BY t.name;
```
