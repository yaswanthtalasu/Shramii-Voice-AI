"""Reviewable Phase 2 text conversation simulator CLI using LangGraph."""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.agents.llm_adapter import GeminiDetailExtractor
from app.config import ConfigurationError, get_settings
from app.constants import TimeSlot
from app.database.mongodb import create_mongo_client, get_mongo_database
from app.database.postgres import create_postgres_engine, create_session_factory, get_db_session
from app.database.repositories.mongo_repo import MongoRepository
from app.database.repositories.postgres_repo import PostgresRepository
from app.schemas.conversation import DetailExtractionResult
from app.services.mock_data import BOOKED_VISITS_SPEC, _det_uuid, get_tomorrow_ist
from app.services.ports import DetailExtractorLLM
from app.workflows.phase2_graph import ConversationState, build_phase2_graph


class DemoFakeDetailLLM(DetailExtractorLLM):
    """Deterministic fake LLM for offline CLI --demo runs when GEMINI_API_KEY is absent."""

    def extract(
        self,
        *,
        customer_text: str,
        language: str,
        appliance_type: str,
        existing_details: dict[str, Any],
    ) -> DetailExtractionResult:
        lower = customer_text.lower()
        if "burning" in lower or "smoke" in lower:
            return DetailExtractionResult(
                is_urgent_safety=True,
                urgency_reason="Customer reported burning smell / smoke.",
            )
        return DetailExtractionResult(
            appliance_issue="AC blowing warm air",
            landmark="Near Indiranagar Metro Station",
            preferred_time_slot=TimeSlot.SLOT_09_11,
            reason="Extracted explicit details from demo turn.",
        )


def run_simulation(
    *,
    visit_index: int,
    turns: list[str],
    use_live_gemini: bool = False,
) -> dict[str, Any]:
    """Execute one simulated conversation against real PostgreSQL + MongoDB."""
    settings = get_settings()
    spec = BOOKED_VISITS_SPEC[visit_index]
    visit_id = str(_det_uuid(spec.key))
    customer_id = str(_det_uuid(spec.customer_key))
    tomorrow = get_tomorrow_ist().isoformat()

    if use_live_gemini:
        llm: DetailExtractorLLM = GeminiDetailExtractor(
            api_key=settings.gemini_api_key,
            model_name=settings.gemini_model,
        )
    else:
        llm = DemoFakeDetailLLM()

    engine = create_postgres_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    mongo_client = create_mongo_client(settings.mongodb_uri)
    try:
        mongo_db = get_mongo_database(mongo_client, settings.mongodb_database)
        mongo_repo = MongoRepository(mongo_db)
        with get_db_session(session_factory) as session:
            pg_repo = PostgresRepository(session)
            graph = build_phase2_graph(
                pg_repo=pg_repo,
                mongo_repo=mongo_repo,
                detail_llm=llm,
            )
            initial_state: ConversationState = {
                "conversation_id": f"sim-{uuid.uuid4()}",
                "visit_id": visit_id,
                "customer_id": customer_id,
                "customer_name": spec.customer_name,
                "appliance_type": spec.appliance.value,
                "scheduled_date": tomorrow,
                "original_time_slot": spec.time_slot.value,
                "language": spec.language.value,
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
            }
            return graph.invoke(initial_state)
    finally:
        mongo_client.close()
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Shramii Phase 2 LangGraph Text Simulator")
    parser.add_argument("--visit-index", type=int, default=0, help="Mock visit index (0-9)")
    parser.add_argument(
        "--turn",
        action="append",
        dest="turns",
        help="Simulated customer turn (pass multiple --turn flags for multi-turn).",
    )
    parser.add_argument(
        "--live-gemini",
        action="store_true",
        help="Use live Gemini API instead of DemoFakeDetailLLM.",
    )
    args = parser.parse_args()
    turns = args.turns or ["1", "AC blowing warm air near Indiranagar Metro, 09:00-11:00"]

    try:
        result = run_simulation(
            visit_index=args.visit_index,
            turns=turns,
            use_live_gemini=args.live_gemini,
        )
    except ConfigurationError as exc:
        print(f"[CONFIG ERROR] {exc}")
        return 1

    print(f"Terminal Status : {result.get('terminal_status')}")
    print(f"Decision Reason : {result.get('decision_reason')}")
    print(f"Human Handoff   : {result.get('human_handoff_required')}")
    print(f"Decision Stub   : {result.get('decision_handoff_payload')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
