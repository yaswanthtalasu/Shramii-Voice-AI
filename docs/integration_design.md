# One-Page Integration Design: Booking Platform <-> Shramii Voice AI

## 1. End-to-End Integration Architecture

```mermaid
flowchart LR
    BP["Existing Booking Platform"] -->|"POST /webhooks/booking-events\n(HMAC-SHA256 + Idempotency-Key)"| GW["Shramii Ingestion Gateway"]
    GW -->|"Upsert customer & visit"| PG["PostgreSQL 17 (Source of Truth)"]
    PG -->|"Pending tomorrow visits"| LG["LangGraph Orchestrator\n(Calling -> Detail -> Decision + FAISS RAG)"]
    LG -->|"ACID slot swap / backfill"| PG
    LG -->|"Transcripts & Audit Logs"| MG["MongoDB 8.2"]
    LG -->|"POST /api/v1/bookings/{id}/status-sync\n(Exponential Backoff + DLQ)"| BP
    LG -->|"Urgent / Unclear / Exhausted Retries"| HQ["Human Escalation Queue"]
```

## 2. API Contracts & Webhook Events

| Direction | Endpoint / Event | Payload Fields | Auth & Validation |
| :--- | :--- | :--- | :--- |
| **Inbound Webhook** | `booking.created` / `booking.updated` | `event_id`, `visit_id`, `customer_id`, `phone`, `language`, `appliance_type`, `scheduled_date`, `time_slot` | `X-Signature-256` HMAC + Pydantic schema validation |
| **Outbound Sync** | `POST /api/v1/bookings/{visit_id}/status-sync` | `visit_id`, `status`, `technician_id`, `time_slot`, `decision_reason`, `idempotency_key` | Bearer JWT / mTLS + `Idempotency-Key: {run_id}:{visit_id}` |
| **Escalation Hook** | `POST /api/v1/escalations` | `visit_id`, `reason`, `urgency`, `transcript_ref`, `run_id` | Bearer JWT + guaranteed delivery via retry queue |

## 3. Reliability, Concurrency & Failure Handling

- **Deduplication & Idempotency:** Inbound webhooks deduplicated by `event_id`; call attempts deduplicated by `UNIQUE(visit_id, attempt_number)`; conversation turns guarded by `turn_id`.
- **Anti-Double-Booking:** PostgreSQL `final_schedule` enforces `UNIQUE(technician_id, scheduled_date, time_slot)` and `DEFERRABLE INITIALLY DEFERRED UNIQUE(visit_id)`.
- **Retries, Backoff & Timeouts:** Outbound HTTP/LLM calls use 10s timeouts and up to 3 exponential-backoff retries (`1s, 2s, 4s`); Calling Agent caps at 3 attempts, Detail Agent caps at 2 clarifications.
- **Unavailable Model / DB:**
  - If **Gemini LLM** is unavailable or returns malformed JSON -> bounded retry then `human_handoff` (no invented data).
  - If **PostgreSQL** is unavailable -> fail fast with `persistence_error` (never pretend persistence worked).
  - If **MongoDB** fails *after* PostgreSQL commits -> `persist_decision_audit_with_retry()` retries twice, then emits `audit_reconciliation_pending=True` with `run_id` for async reconciliation.
