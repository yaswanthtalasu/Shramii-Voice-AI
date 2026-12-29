# Shramii Voice AI Appointment Management System

Phase 1 implements the **Project Foundation and Database Layer** for an AI-powered field-service appointment confirmation and rescheduling system for a home appliance repair company.

> **Scope (Phase 1):** Text-based simulation foundation, PostgreSQL transactional schema & Alembic migrations, MongoDB conversational & audit repositories, reproducible `Asia/Kolkata` mock data seeding, and unit/integration tests. LLM agents, LangGraph orchestration, FAISS RAG, LangSmith, and Streamlit UI will be added in Phase 2+.

---

## Project Objective

Manage daily field-service operations for a home appliance repair company:
- **10 customer visits** booked for tomorrow (`Asia/Kolkata`)
- **3 technicians** with distinct appliance specializations
- **4 waiting-list customers** eligible for open/cancelled slots
- **English (`en`) & Hindi (`hi`)** customer support

Planned multi-agent architecture (Phase 2+):
1. **Calling Agent** — Conducts simulated text conversations in English/Hindi.
2. **Detail Agent** — Extracts structured appliance, problem, landmark, urgency, and slot details (plus RAG for FAQs).
3. **Decision Agent** — Applies scheduling business rules, executes transactional PostgreSQL updates, and logs audit decisions.

---

## Why Both PostgreSQL and MongoDB Are Required

| Concern | PostgreSQL (Source of Truth) | MongoDB (Conversational & Audit Store) |
| :--- | :--- | :--- |
| **Role** | Transactional state & slot allocation | Flexible transcripts, NLP extractions, AI reasoning |
| **Guarantees** | ACID transactions, foreign keys, `CHECK` constraints, `UNIQUE(technician_id, scheduled_date, time_slot)` | Schema flexibility for evolving message turns, multilingual text, nested `missing_fields` |
| **Collections / Tables** | `customers`, `technicians`, `visits`, `waiting_list`, `call_responses`, `final_schedule` | `call_transcripts`, `extracted_details`, `agent_decision_logs` |
| **Cross-DB Link** | Primary UUIDs (`visit_id`, `customer_id`) | Indexed string UUIDs (`visit_id`, `customer_id`) |

---

## Project Structure

```text
shramii-voice-ai-agent/
├── app/
│   ├── agents/                 # Phase 2+: Calling, Detail, Decision agents
│   ├── workflows/              # Phase 2+: LangGraph state machine
│   ├── rag/                    # Phase 2+: FAISS knowledge base retriever
│   ├── database/
│   │   ├── postgres.py         # SQLAlchemy engine, session & health check
│   │   ├── mongodb.py          # PyMongo client, indexes & health check
│   │   ├── models/tables.py    # PostgreSQL ORM tables & constraints
│   │   └── repositories/
│   │       ├── postgres_repo.py
│   │       └── mongo_repo.py
│   ├── schemas/                # Pydantic validation schemas
│   ├── services/
│   │   └── mock_data.py        # Idempotent Asia/Kolkata mock dataset
│   ├── config.py               # .env loading & startup validation
│   └── constants.py            # Enums, time slots, business rules
├── data/
│   ├── mock/
│   ├── knowledge_base/
│   └── training/
├── docs/
│   └── architecture.md         # DB relationships, SQL queries & agent plan
├── migrations/                 # Alembic migration scripts
├── scripts/
│   ├── check_connections.py    # Verify PostgreSQL & MongoDB connectivity
│   └── seed_data.py            # Idempotent mock data seeder
├── tests/
│   ├── unit/                   # Pure unit tests (no DB required)
│   └── integration/            # Real PostgreSQL & MongoDB tests
├── .env.example
├── .gitignore
├── alembic.ini
├── pytest.ini
└── requirements.txt
```

---

## Database Design Summary

- **`customers`**: Customer profile, `preferred_language` (`en` / `hi`), `do_not_call` opt-out flag.
- **`technicians`**: Technician name, `specialization` (`TEXT[]`), `availability_status` (`available`, `busy`, `on_leave`).
- **`visits`**: Booked visit linked to `customers`, `scheduled_date`, `status` (8 lifecycle states), `original_time_slot`.
- **`waiting_list`**: Customers waiting for an open slot matching date, time slot, priority, and appliance.
- **`call_responses`**: Attempt-numbered audit log (`UNIQUE(visit_id, attempt_number)`).
- **`final_schedule`**: Authoritative technician-slot allocation table with:
  - `UNIQUE(technician_id, scheduled_date, time_slot)` to prevent double-booking at the database level.
  - `DEFERRABLE INITIALLY DEFERRED UNIQUE(visit_id)` so rescheduling can reserve a new slot *before* releasing the old one inside a single transaction.

---

## Environment Setup (Windows PowerShell)

1. **Create and activate Python 3.11 virtual environment:**
   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Configure environment variables:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Edit `.env` and set `DATABASE_URL`, `MONGODB_URI`, and `MONGODB_DATABASE`:
   ```env
   DATABASE_URL=postgresql+psycopg://postgres:your_password@localhost:5432/shramii_voice_ai
   MONGODB_URI=mongodb://localhost:27017
   MONGODB_DATABASE=shramii_voice_ai
   ```

3. **Verify database connections:**
   ```powershell
   python scripts/check_connections.py
   ```

---

## Migration Commands

Run Alembic migrations to create all PostgreSQL tables, constraints, and indexes:
```powershell
alembic upgrade head
```

Rollback the latest migration if needed:
```powershell
alembic downgrade -1
```

---

## Mock Data Generation

Run the idempotent seed script (safe to execute multiple times without creating duplicates):
```powershell
python scripts/seed_data.py
```

This seeds:
- 3 technicians (`AC`/`Microwave`, `Refrigerator`/`Water Purifier`, `Washing Machine`/`Dishwasher`)
- 10 booked visits for **tomorrow** (`Asia/Kolkata`) with conflict-free `final_schedule` allocations
- 4 waiting-list customers
- 10 initial `extracted_details` documents in MongoDB

---

## Test Execution

Run **unit tests** (no external DB required):
```powershell
pytest tests/unit -v
```

Run **integration tests** (requires real PostgreSQL via `DATABASE_URL` / `TEST_DATABASE_URL` and MongoDB via `MONGODB_URI`):
```powershell
pytest tests/integration -v
```

Run **all tests**:
```powershell
pytest -v
```

---

## Streamlit Simulator & Dashboard (Phase 5)

```powershell
.\.venv\Scripts\python.exe -m streamlit run app\ui\streamlit_app.py
```

Includes:
- **Interactive Chat (Default):** Multi-turn `st.chat_message` / `st.chat_input` session per visit, pausing cleanly between turns without treating idle reruns as no-answer, plus an explicit **Simulate No Answer** button and **Start New Chat for This Visit**.
- **Customers & New Booking:** Manual customer registration (deduplicated by normalized phone, no silent overwrite), skill-based technician assignment, duplicate booking prevention, and explicit waiting-list fallback.
- **Bookings & Schedule:** Real PostgreSQL active/cancelled views with **All / User-Created Only / Demo Benchmark (10 Mock)** scope separation and read-only duplicate/provenance audit.
- **Batch / Scenario Test:** Multi-line batch runner for repeatable scenario verification.

---

## LangSmith Tracing (REQUIRED for Submission)

Actual LangSmith trace links are **REQUIRED** for final assignment submission. Set `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT=shramii-voice-ai-agent`, and `LANGSMITH_ENDPOINT` (e.g. `https://aws.api.smith.langchain.com` for AWS-hosted workspaces) in `.env`. When configured, `app/services/tracing.py` automatically enables LangGraph tracing.
- **Verified AWS Ingest & Public Trace Links (`https://aws.api.smith.langchain.com`, `project=shramii-voice-ai-agent`):**
  - Trace 1: <https://aws.smith.langchain.com/public/e9a312a6-180a-44b8-bb1b-f0584736d955/r/32721ac0-7bd0-44f1-938e-419e74bae5c8?start_time=2026-12-29T12%3A27%3A52.343398Z>
  - Trace 2: <https://aws.smith.langchain.com/public/8e2e9059-759b-4172-b35f-caa86d9adcdf/r/f20f679b-5ed1-4fee-b88c-fafd49db4bab?start_time=2026-12-29T12%3A27%3A52.58009Z>

---

## MongoDB Human Escalation Query

```javascript
db.agent_decision_logs
  .find(
    { human_handoff_required: true },
    { _id: 0, visit_id: 1, agent_name: 1, action: 1, decision_reason: 1, timestamp: 1 }
  )
  .sort({ timestamp: -1 });
```

