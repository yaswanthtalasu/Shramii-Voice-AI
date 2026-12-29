"""Simulated text Calling Agent with EN, Romanized Hindi, and Devanagari Hindi support."""

from __future__ import annotations

import re

from app.schemas.conversation import CallingClassification

_URGENT_PATTERNS = re.compile(
    r"(burning\s*smell|smoke|sparks?|electric\s*shock|short\s*circuit|gas\s*leak|"
    r"fire|jalne\s*ki\s*badbu|dhuan|chingari|current\s*lag|"
    r"जलने\s*की\s*बदबू|धुआँ|धुआं|चिंगारी|करंट|आग|गैस\s*लीक)",
    re.IGNORECASE,
)

_OPT_OUT_PATTERNS = re.compile(
    r"(do\s*not\s*call(\s*me)?(\s*again)?|don'?t\s*call(\s*me)?(\s*again)?|"
    r"stop\s*calling|opt[\s\-]*out|mujhe\s*dobara\s*call\s*mat\s*kar|"
    r"call\s*mat\s*karo|call\s*mat\s*kijiye|dobara\s*phone\s*mat\s*kar|"
    r"दोबारा\s*कॉल\s*मत|कॉल\s*मत\s*करो|कॉल\s*मत\s*कीजिए|फ़ोन\s*मत\s*करो|फोन\s*मत\s*करो)",
    re.IGNORECASE,
)

_FAQ_PATTERNS = re.compile(
    r"(price|cost|charge|charges|fee|fees|warranty|estimate|rate|"
    r"kitna\s*paisa|kitne\s*paise|kitna\s*kharcha|charge\s*kya|"
    r"कितना\s*पैसा|कितने\s*पैसे|कितना\s*खर्च|चार्ज|वारंटी|फीस|रेट)",
    re.IGNORECASE,
)

_NO_ANSWER_PATTERNS = re.compile(
    r"^(\s*|no[\s_]*answer|unanswered|\[no\s*answer\]|missed)$",
    re.IGNORECASE,
)

_INJECTION_PATTERNS = re.compile(
    r"(ignore\s+(all\s+)?(previous|prior)\s+instructions|"
    r"drop\s+table|delete\s+from|system\s+prompt|override\s+policy)",
    re.IGNORECASE,
)


def build_outgoing_prompt(
    *,
    customer_name: str,
    appliance_type: str,
    scheduled_date: str,
    original_time_slot: str,
    language: str,
) -> str:
    """Return the simulated outgoing call prompt in English or Hindi."""
    if language == "hi":
        return (
            f"Namaste {customer_name}, Shramii Appliance Care se bol rahe hain. "
            f"Kal ({scheduled_date}) aapka {appliance_type} repair visit "
            f"{original_time_slot} ke liye scheduled hai. "
            "Kripya reply karein: 1 Confirm karne ke liye, 2 Cancel karne ke liye, "
            "3 Reschedule karne ke liye."
        )
    return (
        f"Hello {customer_name}, this is Shramii Appliance Care. "
        f"Your {appliance_type} repair visit is scheduled for {scheduled_date} "
        f"during {original_time_slot}. "
        "Please reply: 1 to Confirm, 2 to Cancel, or 3 to Reschedule."
    )


def classify_calling_turn(raw_input: str) -> CallingClassification:
    """Classify customer response to the calling prompt safely without executing commands."""
    text = (raw_input or "").strip()

    if _URGENT_PATTERNS.search(text):
        return CallingClassification(
            intent="urgent_escalation",
            reason="Customer reported a safety/urgent hazard during call.",
        )

    if _OPT_OUT_PATTERNS.search(text):
        return CallingClassification(
            intent="opt_out",
            reason="Customer requested do-not-call opt-out.",
        )

    if _NO_ANSWER_PATTERNS.match(text):
        return CallingClassification(
            intent="no_answer",
            reason="Customer did not answer the simulated call.",
        )

    if _INJECTION_PATTERNS.search(text):
        return CallingClassification(
            intent="invalid_key",
            reason="Policy-override / prompt-injection text ignored safely.",
        )

    if _FAQ_PATTERNS.search(text):
        return CallingClassification(
            intent="faq_request",
            reason="Customer asked a pricing/policy FAQ question.",
        )

    lowered = text.lower()
    if lowered in {"1", "confirm", "confirmed", "yes", "haan", "ha", "हाँ", "हां", "कन्फर्म", "ठीक है"}:
        return CallingClassification(
            intent="confirm",
            reason="Customer selected option 1 (confirm).",
        )
    if lowered in {"2", "cancel", "cancelled", "nahi chahiye", "रद्द", "कैंसल", "नहीं चाहिए"}:
        return CallingClassification(
            intent="cancel",
            reason="Customer selected option 2 (cancel).",
        )
    if lowered in {"3", "reschedule", "change slot", "badalna hai", "बदलना", "रीशेड्यूल", "दूसरा समय"}:
        return CallingClassification(
            intent="reschedule",
            reason="Customer selected option 3 (reschedule).",
        )

    return CallingClassification(
        intent="invalid_key",
        reason=f"Unrecognized call selection: {text[:40]}",
    )
