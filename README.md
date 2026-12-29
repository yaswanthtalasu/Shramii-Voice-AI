# Shramii Voice AI — Appointment Management System

An AI-powered field-service appointment management system for a home appliance repair company. Built with **LangGraph**, **LangChain**, **Gemini**, **FAISS**, **PostgreSQL**, **MongoDB**, **LangSmith**, and **Streamlit** (text-based simulation).

---

## 1. System Architecture & Workflow

```mermaid
flowchart TD
    UI["Streamlit UI (Interactive Chat & Customer Booking)"] --> LG["LangGraph State Coordinator"]
    LG --> CA["Calling Agent (1=Confirm, 2=Cancel, 3=Reschedule, No-Answer, Opt-Out)"]
    CA -->|"Urgent / Exhausted Retries"| HH["Human Handoff Queue"]
    CA -->|"Opt-Out (EN/HI)"| PG_OPT["PostgreSQL (do_not_call=True, Visit Kept)"]
    CA -->|"FAQ Question"| RAG["FAISS Grounded FAQ Retriever"]
    RAG -->|"Answerable [source_id]"| CA
    RAG -->|"Unknown Price / Out of Scope"| HH
    CA -->|"Cancel"| DEC["Decision Agent (Deterministic Python Scheduling)"]
    CA -->|"Confirm / Reschedule"| DA["Detail Agent (Gemini Structured Extraction)"]
    DA -->|"Safety Hazard / Max Clarifications"| HH
    DA -->|"Valid Details & Slot"| DEC
    DEC --> PG["PostgreSQL (Visits, Technicians, Waitlist, Final Schedule)"]
    DEC --> MG["MongoDB (Transcripts, Extracted Details, Decision Logs)"]
    LG --> LS["LangSmith Traces"]
```

For full entity relationships, business rules, and external booking platform integration contracts, see [System Architecture](docs/architecture.md) and [Integration Design](docs/integration_design.md).

---

## 2. Project Objective

Automate daily appointment confirmation, detail collection, rescheduling, and waiting-list backfill for:
- **10 customer visits** booked for tomorrow (`Asia/Kolkata`)
- **3 technicians** with distinct appliance specializations
- **4 waiting-list customers** eligible for freed slots
- **English (`en`) & Hindi (`hi`)** customer conversations

### Multi-Agent Responsibilities
1. **Calling Agent** — Sends simulated outgoing confirmation prompts (`1` Confirm, `2` Cancel, `3` Reschedule), enforces bounded retries, preserves visits on no-answer, and persists `do_not_call` opt-outs without cancelling existing appointments.
2. **Detail Agent + FAISS RAG** — Extracts structured appliance issues, landmarks, and exact time slots (`09:00-11:00`, `11:00-13:00`, `14:00-16:00`, `16:00-18:00`) in English/Hindi, handles contradictions and vague times via bounded clarification, escalates safety hazards immediately, and answers grounded FAQs with `[source_id]` citations without inventing prices.
3. **Decision Agent** — Executes deterministic, ACID-compliant PostgreSQL scheduling updates (`confirm`, `cancel` + priority/FIFO waiting-list backfill, atomic `reschedule`) and logs one-line audit reasons to MongoDB.

---

## 3. Why Both PostgreSQL and MongoDB Are Used

| Database | Role | Key Responsibilities |
| :--- | :--- | :--- |
| **PostgreSQL** | Authoritative Source of Truth | ACID transactions, foreign keys, `UNIQUE(technician_id, scheduled_date, time_slot)` anti-double-booking, `DEFERRABLE UNIQUE(visit_id)` atomic rescheduling, `customers`, `technicians`, `visits`, `waiting_list`, `call_responses`, `final_schedule`. |
| **MongoDB** | Conversational & Audit Store | Flexible multilingual `call_transcripts`, structured `extracted_details`, and `agent_decision_logs` linked to PostgreSQL via UUIDs. |

---

## 4. Project Structure

```text
shramii-voice-ai-agent/
├── app/
│   ├── agents/          # Calling, Detail, Decision agents & Gemini adapter
│   ├── workflows/       # LangGraph state machine (interactive & batch modes)
│   ├── rag/             # FAISS grounded appliance FAQ retriever
│   ├── database/        # PostgreSQL (SQLAlchemy/Alembic) & MongoDB (PyMongo)
│   ├── schemas/         # Pydantic validation & structured output models
│   ├── services/        # Booking, Scheduling, Tracing, Redaction & Mock Data
│   └── ui/              # Streamlit Interactive Simulator & Operations Dashboard
├── data/
│   ├── knowledge_base/  # Grounded appliance FAQ & fixed inspection fee list
│   └── training/        # 10 structured extraction JSONL examples (EN/HI)
├── docs/                # Architecture, Integration Design, Demo Guide & Final Status
├── migrations/          # Alembic database migrations
├── scripts/             # Connection check, idempotent seeder & CLI simulator
└── tests/               # Unit tests & real PostgreSQL/MongoDB integration tests
```

---

## 5. Quick Setup & Launch (Windows PowerShell)

1. **Create & activate Python 3.11 environment:**
   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
2. **Configure environment:** Copy `.env.example` to `.env` and set `DATABASE_URL`, `MONGODB_URI`, `MONGODB_DATABASE`, `GEMINI_API_KEY`, and `LANGSMITH_API_KEY`.
3. **Initialize database & launch dashboard:**
   ```powershell
   alembic upgrade head
   python scripts/seed_data.py
   streamlit run app/ui/streamlit_app.py
   ```
4. **Run verification suite (`52` unit & integration tests):**
   ```powershell
   pytest -v
   ```

---

## 6. Reference Database Queries

### Tomorrow's Schedule Grouped by Technician (PostgreSQL)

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

### Human Escalation Audit Query (MongoDB)

```javascript
db.agent_decision_logs
  .find(
    { human_handoff_required: true },
    { _id: 0, visit_id: 1, agent_name: 1, action: 1, decision_reason: 1, timestamp: 1 }
  )
  .sort({ timestamp: -1 });
```

---

## 7. LangSmith Verification Traces

- **Successful Confirmation Trace:** <https://aws.smith.langchain.com/public/e9a312a6-180a-44b8-bb1b-f0584736d955/r/32721ac0-7bd0-44f1-938e-419e74bae5c8?start_time=2026-12-29T12%3A27%3A52.343398Z>
- **Escalated / Human Handoff Trace:** <https://aws.smith.langchain.com/public/8e2e9059-759b-4172-b35f-caa86d9adcdf/r/f20f679b-5ed1-4fee-b88c-fafd49db4bab?start_time=2026-12-29T12%3A27%3A52.58009Z>

---

## 8. Documentation

- [System Architecture & Business Rules](docs/architecture.md)
- [Booking Platform Integration Design](docs/integration_design.md)
- [3-Minute Demo Script & 20-Minute Review Guide](docs/demo_and_review_guide.md)
- [Final Verification Status & 8-Scenario Results](docs/FINAL_STATUS.md)
