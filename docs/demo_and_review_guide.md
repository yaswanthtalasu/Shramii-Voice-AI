# 3-Minute Demo Script & 20-Minute Technical Review Guide

## Part 1: 3-Minute Live Demo Script

1. **0:00–0:30 — Health & Architecture Overview:**
   - Start Streamlit: `.\.venv\Scripts\python.exe -m streamlit run app\ui\streamlit_app.py`
   - Show sidebar health badges: PostgreSQL 17 Online, MongoDB 8.2.5 Online, Gemini LLM, LangSmith status.
2. **0:30–1:15 — Tomorrow's Schedule & Seeded State:**
   - Open **Tomorrow Schedule (By Technician)** tab showing 10 visits across 3 specialized technicians (`Rajesh Verma`, `Suresh Nair`, `Vikram Kulkarni`) with zero conflicts, plus **Waiting List & Human Handoff** tab (4 waiting entries).
3. **1:15–2:15 — Interactive Multi-Turn Chat Simulator (Default Mode):**
   - Select `Aarav Sharma | AC | 09:00-11:00`, observe the assistant greeting paused cleanly at `Stage: calling` (`Turn Index: 0`).
   - Reply `1` in `st.chat_input` → observe transition to `Stage: detail` (`awaiting_input=True`).
   - Reply `AC blowing warm air near Indiranagar Metro, 09:00-11:00` → observe `confirm` + `Phase3DecisionAgent` persistence in the same `conversation_id`!
   - Also demonstrate **Simulate No Answer** or switching to **Batch / Scenario Test** mode for multi-line scenarios.
4. **2:15–3:00 — Safety Escalation & Suite Verification:**
   - Run an urgent turn (`There is a burning smell and smoke`) → show immediate `human_handoff` with zero DIY troubleshooting and entry appearing in **Human Handoff Queue**.
   - Mention full test suite (`pytest -v`) verifying all 8 assignment edge cases.

---

## Part 2: 20-Minute Technical Walkthrough Guide (For Yaswanth)

- **Why PostgreSQL + MongoDB (`app/database/`):** PostgreSQL guarantees ACID slot uniqueness (`UNIQUE(technician_id, scheduled_date, time_slot)` + `DEFERRABLE UNIQUE(visit_id)` for atomic `INSERT`-before-`DELETE` rescheduling). MongoDB stores flexible multilingual transcripts, extracted details, and decision logs linked by UUID.
- **Deterministic Scheduling vs LLM (`app/services/scheduling_service.py`):** The LLM *only* extracts structured facts (`DetailExtractionResult` via Pydantic); Python owns all scheduling math, priority+FIFO waiting-list backfill (`FOR UPDATE SKIP LOCKED`), and slot swaps.
- **Grounded FAISS RAG (`app/rag/faq_rag.py`):** Uses FAISS `IndexFlatIP` with `min_score=0.25` and explicit `[source_id]` citations; unknown repair costs (`FAQ-003`) always escalate rather than inventing quotes.
- **Tradeoffs:** Local hashed embeddings avoid 500MB PyTorch downloads on Windows while keeping the `FAISS` interface swappable with Gemini embeddings; `Phase3DecisionAgent` and `Phase2` stubs share `DecisionSchedulingPort` so unit tests stay isolated while end-to-end tests hit real PostgreSQL 17 and MongoDB 8.2.
