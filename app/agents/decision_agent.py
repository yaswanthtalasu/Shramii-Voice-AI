"""Phase 3 Decision Agent backed by deterministic SchedulingService."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from app.constants import TimeSlot
from app.services.ports import DecisionSchedulingPort
from app.services.scheduling_service import DecisionOutcome, SchedulingService


class Phase3DecisionAgent(DecisionSchedulingPort):
    """Deterministic Decision Agent executing transactional PostgreSQL scheduling."""

    def __init__(self, scheduling_service: SchedulingService, *, default_date: date) -> None:
        self.scheduling = scheduling_service
        self.default_date = default_date

    def submit_intent(
        self,
        *,
        visit_id: str,
        intent: str,
        extracted_details: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]:
        vid = uuid.UUID(visit_id)
        outcome: DecisionOutcome

        if intent == "confirm":
            slot_val = extracted_details.get("preferred_time_slot")
            requested_slot = TimeSlot(slot_val) if slot_val else None
            outcome = self.scheduling.confirm_visit(
                visit_id=vid, requested_slot=requested_slot
            )
        elif intent == "cancel":
            outcome = self.scheduling.cancel_and_backfill(visit_id=vid)
        elif intent == "reschedule":
            slot_val = extracted_details.get("preferred_time_slot")
            if not slot_val:
                outcome = DecisionOutcome(
                    action="human_handoff",
                    visit_status="human_handoff",
                    scheduling_completed=False,
                    reason="Reschedule requested without an exact confirmed time slot.",
                    human_handoff_required=True,
                )
            else:
                outcome = self.scheduling.reschedule_visit(
                    visit_id=vid,
                    new_date=self.default_date,
                    new_time_slot=TimeSlot(slot_val),
                )
        else:
            outcome = DecisionOutcome(
                action="human_handoff",
                visit_status="human_handoff",
                scheduling_completed=False,
                reason=f"Unsupported decision intent '{intent}'.",
                human_handoff_required=True,
            )

        return {
            "visit_id": visit_id,
            "handed_off_to": "Phase3DecisionAgent",
            "pending_intent": intent,
            "action": outcome.action,
            "visit_status": outcome.visit_status,
            "scheduling_completed": outcome.scheduling_completed,
            "human_handoff_required": outcome.human_handoff_required,
            "available_alternatives": list(outcome.available_alternatives),
            "backfilled_waiting_id": outcome.backfilled_waiting_id,
            "backfilled_visit_id": outcome.backfilled_visit_id,
            "reason": outcome.reason,
        }
