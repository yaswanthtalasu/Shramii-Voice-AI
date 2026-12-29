"""Configurable LangChain + Gemini structured-output adapter for Detail Agent."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_google_genai import ChatGoogleGenerativeAI

from app.constants import VALID_TIME_SLOTS
from app.schemas.conversation import DetailExtractionResult
from app.services.ports import DetailExtractorLLM

_SYSTEM_PROMPT = f"""You are a structured information extractor for a home appliance repair service.
Customers may reply in English, Hindi, or Hinglish.

STRICT RULES:
1. Extract ONLY facts explicitly stated by the customer. NEVER invent or guess values.
2. preferred_time_slot MUST be exactly one of {VALID_TIME_SLOTS}, or null if missing or vague.
3. If the customer gives a vague time (e.g. "after lunch", "maybe evening", "dopahar ke baad", "shaam ko"), set is_vague_time=true and preferred_time_slot=null.
4. If the customer contradicts a confirmation (e.g. "Actually, I will not be home", "main ghar par nahi rahunga"), set is_contradiction=true.
5. If the customer mentions safety hazards (burning smell, smoke, sparks, electric shock, gas leak, jalne ki badbu, dhuan, chingari), set is_urgent_safety=true. Do NOT provide repair troubleshooting.
6. If the customer asks about prices, charges, warranty, or policy, set is_faq_request=true. NEVER invent any price.
7. If the customer asks not to be called again (e.g. "do not call me again", "mujhe dobara call mat karo"), set is_opt_out=true.
8. List any still-missing fields among ["appliance_issue", "landmark", "preferred_time_slot"] in missing_fields.
"""


class GeminiDetailExtractor(DetailExtractorLLM):
    """Live LangChain + Gemini structured extractor."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model_name: str = "gemini-3.5-flash-lite",
        temperature: float = 0.0,
    ) -> None:
        self.api_key = api_key
        self.model_name = model_name
        self.temperature = temperature
        self._structured_llm: Any = None

    def _get_client(self) -> Any:
        if not self.api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not configured. Provide GEMINI_API_KEY or inject a fake LLM for tests."
            )
        if self._structured_llm is None:
            llm = ChatGoogleGenerativeAI(
                model=self.model_name,
                google_api_key=self.api_key,
                temperature=self.temperature,
            )
            self._structured_llm = llm.with_structured_output(DetailExtractionResult)
        return self._structured_llm

    def extract(
        self,
        *,
        customer_text: str,
        language: str,
        appliance_type: str,
        existing_details: dict[str, Any],
    ) -> DetailExtractionResult:
        client = self._get_client()
        user_prompt = (
            f"Language: {language}\n"
            f"Appliance: {appliance_type}\n"
            f"Already collected details: {existing_details}\n"
            f"Customer message: {customer_text}"
        )
        result = client.invoke(
            [SystemMessage(content=_SYSTEM_PROMPT), HumanMessage(content=user_prompt)]
        )
        if not isinstance(result, DetailExtractionResult):
            return DetailExtractionResult.model_validate(result)
        return result
