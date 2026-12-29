"""LangSmith trace configuration helper (gracefully degrades when key is absent)."""

from __future__ import annotations

import os

from app.config import Settings


def configure_langsmith_tracing(settings: Settings) -> tuple[bool, str]:
    """Enable LangSmith tracing when LANGSMITH_API_KEY is configured."""
    if settings.langsmith_api_key:
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGSMITH_TRACING"] = "true"
        os.environ["LANGCHAIN_API_KEY"] = settings.langsmith_api_key
        os.environ["LANGSMITH_API_KEY"] = settings.langsmith_api_key
        os.environ["LANGCHAIN_PROJECT"] = settings.langsmith_project
        os.environ["LANGSMITH_PROJECT"] = settings.langsmith_project
        endpoint = settings.langsmith_endpoint or "https://api.smith.langchain.com"
        os.environ["LANGCHAIN_ENDPOINT"] = endpoint
        os.environ["LANGSMITH_ENDPOINT"] = endpoint
        return True, f"LangSmith tracing enabled (project={settings.langsmith_project}, endpoint={endpoint})"

    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    os.environ["LANGSMITH_TRACING"] = "false"
    return (
        False,
        "LANGSMITH_API_KEY is not set; local execution works without remote LangSmith traces.",
    )
