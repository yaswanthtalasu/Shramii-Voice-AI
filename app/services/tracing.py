"""LangSmith trace configuration helper (gracefully degrades when key is absent)."""

from __future__ import annotations

import os

from app.config import Settings


def configure_langsmith_tracing(settings: Settings) -> tuple[bool, str]:
    """Enable LangSmith tracing when LANGSMITH_API_KEY is configured."""
    if settings.langsmith_api_key:
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGCHAIN_API_KEY"] = settings.langsmith_api_key
        os.environ["LANGCHAIN_PROJECT"] = settings.langsmith_project
        return True, f"LangSmith tracing enabled (project={settings.langsmith_project})"

    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    return (
        False,
        "LANGSMITH_API_KEY is not set; local execution works without remote LangSmith traces.",
    )
