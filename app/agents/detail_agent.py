"""Detail Agent for English/Hindi structured extraction and policy enforcement."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.constants import VALID_TIME_SLOTS
from app.schemas.conversation import DetailExtractionResult
from app.services.ports import DetailExtractorLLM


def build_detail_prompt(
    *,
    missing_fields: list[str],
    language: str,
    clarification_reason: str | None = None,
    available_slots: list[str] | None = None,
    scheduled_date: str | None = None,
) -> str:
    """Build a concise follow-up prompt requesting visit date, missing fields, and only available slots."""
    slot_choices = available_slots if available_slots is not None else list(VALID_TIME_SLOTS)
    slots_text = ", ".join(slot_choices) if slot_choices else "no available slots"

    if language == "hi":
        prefix = f"{clarification_reason} " if clarification_reason else ""
        date_hint = (
            f"Visit ki tareekh ({scheduled_date} ya aapki pasand ki date), "
            if scheduled_date
            else "Visit ki tareekh, "
        )
        parts = []
        if "appliance_issue" in missing_fields:
            parts.append("appliance mein kya samasya hai")
        if "landmark" in missing_fields:
            parts.append("aapke ghar ke paas ka landmark")
        if "preferred_time_slot" in missing_fields:
            parts.append(f"uplabdh time slot ({slots_text} mein se ek)")
        joined = ", ".join(parts) if parts else "zaroori jaankari"
        return f"{prefix}Kripya batayein: {date_hint}{joined}."

    prefix = f"{clarification_reason} " if clarification_reason else ""
    date_hint = (
        f"your preferred visit date (currently {scheduled_date}), "
        if scheduled_date
        else "your preferred visit date, "
    )
    parts = []
    if "appliance_issue" in missing_fields:
        parts.append("the appliance issue")
    if "landmark" in missing_fields:
        parts.append("a nearby address landmark")
    if "preferred_time_slot" in missing_fields:
        parts.append(f"an available time slot ({slots_text})")
    joined = ", ".join(parts) if parts else "the required details"
    return f"{prefix}Please share {date_hint}{joined}."


def compute_missing_fields(details: dict[str, Any]) -> list[str]:
    """Return required detail fields that are still null/empty."""
    missing: list[str] = []
    if not details.get("appliance_issue"):
        missing.append("appliance_issue")
    if not details.get("landmark"):
        missing.append("landmark")
    if not details.get("preferred_time_slot"):
        missing.append("preferred_time_slot")
    return missing


def run_detail_extraction(
    *,
    llm: DetailExtractorLLM,
    customer_text: str,
    language: str,
    appliance_type: str,
    existing_details: dict[str, Any],
) -> tuple[DetailExtractionResult | None, str | None]:
    """Invoke the configured LLM extractor and guard against malformed outputs."""
    try:
        raw = llm.extract(
            customer_text=customer_text,
            language=language,
            appliance_type=appliance_type,
            existing_details=existing_details,
        )
        if not isinstance(raw, DetailExtractionResult):
            validated = DetailExtractionResult.model_validate(raw)
        else:
            validated = raw
        return validated, None
    except (ValidationError, ValueError, TypeError) as exc:
        return None, f"Malformed model output: {exc}"
