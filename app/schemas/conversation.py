"""Phase 2 schemas for simulated conversations, structured LLM extraction, and intents."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.constants import TimeSlot

CallingIntent = Literal[
    "confirm",
    "cancel",
    "reschedule",
    "no_answer",
    "opt_out",
    "invalid_key",
    "urgent_escalation",
    "faq_request",
]

TerminalPhase2Status = Literal[
    "confirm_intent_ready",
    "cancel_intent_ready",
    "reschedule_intent_ready",
    "no_answer",
    "opt_out_recorded",
    "human_handoff",
    "faq_handoff",
    "blocked_do_not_call",
    "already_terminal",
    "persistence_error",
]


class CallingClassification(BaseModel):
    """Structured result of interpreting the customer's initial call response."""

    intent: CallingIntent
    reason: str = Field(..., min_length=1, max_length=240)


class DetailExtractionResult(BaseModel):
    """Structured extraction output from the Detail Agent (EN/HI).

    Only explicitly provided facts may be populated; never invent values.
    """

    appliance_issue: str | None = Field(
        default=None,
        description="Explicitly stated appliance problem; null if not provided.",
    )
    landmark: str | None = Field(
        default=None,
        description="Explicitly stated address landmark; null if not provided.",
    )
    preferred_date: str | None = Field(
        default=None,
        description="Explicitly stated visit date (YYYY-MM-DD), or null if not provided.",
    )
    preferred_time_slot: TimeSlot | None = Field(
        default=None,
        description="Exact slot from 09:00-11:00, 11:00-13:00, 14:00-16:00, 16:00-18:00; null if vague or missing.",
    )
    is_vague_time: bool = Field(
        default=False,
        description="True when customer gave a vague time such as 'after lunch' or 'shaam ko'.",
    )
    vague_time_phrase: str | None = None
    is_contradiction: bool = Field(
        default=False,
        description="True when customer contradicts an earlier confirmation (e.g. 'Actually, I will not be home').",
    )
    contradiction_reason: str | None = None
    is_urgent_safety: bool = Field(
        default=False,
        description="True for safety/urgent hazards: burning smell, smoke, sparks, electric shock, gas leak.",
    )
    urgency_reason: str | None = None
    is_faq_request: bool = Field(
        default=False,
        description="True when customer asks about pricing, warranty, charges, or company policy.",
    )
    faq_topic: str | None = None
    is_opt_out: bool = Field(
        default=False,
        description="True when customer asks not to be called again (EN or HI).",
    )
    missing_fields: list[str] = Field(default_factory=list)
    reason: str = Field(default="Extracted explicit details.")
