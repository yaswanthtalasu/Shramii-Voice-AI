"""Log redaction helpers to prevent credential/secret leakage in logs."""

from __future__ import annotations

import re

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"AIza[0-9A-Za-z\-_]{20,}"), "[REDACTED_GEMINI_KEY]"),
    (re.compile(r"lsv2_[A-Za-z0-9_]{16,}"), "[REDACTED_LANGSMITH_KEY]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-\._~\+\/]+=*"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(r"(postgresql(?:\+\w+)?://[^:\s]+:)[^@\s]+(@)"),
        r"\1[REDACTED_PASSWORD]\2",
    ),
    (
        re.compile(r"(mongodb(?:\+srv)?://[^:\s]+:)[^@\s]+(@)"),
        r"\1[REDACTED_PASSWORD]\2",
    ),
    (
        re.compile(r"(?:\+?91[\-\s]?)?[6-9]\d{9}"),
        "[REDACTED_PHONE]",
    ),
)


def redact_secrets(text: str) -> str:
    """Mask API keys, bearer tokens, and database passwords in log messages."""
    masked = text
    for pattern, replacement in _SECRET_PATTERNS:
        masked = pattern.sub(replacement, masked)
    return masked
