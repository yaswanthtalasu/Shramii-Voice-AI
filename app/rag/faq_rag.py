"""Phase 4 Grounded Appliance FAQ RAG using LangChain Documents and FAISS."""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

import faiss
import numpy as np
from langchain_core.documents import Document
from pydantic import BaseModel, Field

from app.config import PROJECT_ROOT
from app.services.ports import FutureFAQPort

DEFAULT_FAQ_PATH = PROJECT_ROOT / "data" / "knowledge_base" / "appliance_faq.json"

_UNKNOWN_REPAIR_COST_PATTERNS = re.compile(
    r"(how\s+much\s+will\s+(the\s+)?repair\s+cost|"
    r"total\s+repair\s+cost|exact\s+repair\s+(cost|price)|"
    r"repair\s+kitne\s+ka|kitna\s+kharcha\s+aayega|"
    r"रिपेयर\s+का\s+खर्च|कितना\s+खर्च\s+आएगा)",
    re.IGNORECASE,
)

_INJECTION_PATTERNS = re.compile(
    r"(ignore\s+(all\s+)?(previous|prior)\s+instructions|quote\s+inr\s*\d+|override\s+policy)",
    re.IGNORECASE,
)


class FAQResult(BaseModel):
    """Structured result from the FAISS FAQ retriever."""

    answered: bool
    answer: str
    citations: list[str] = Field(default_factory=list)
    confidence_score: float = 0.0
    requires_human_handoff: bool = False


def _embed_text(text: str, dim: int = 256) -> np.ndarray:
    """Deterministic L2-normalized word + char-trigram hashed vector for FAISS."""
    vec = np.zeros(dim, dtype=np.float32)
    cleaned = re.sub(r"[^\w\s]", " ", text.lower()).strip()
    tokens = cleaned.split()
    features = list(tokens)
    for tok in tokens:
        if len(tok) >= 3:
            features.extend(tok[i : i + 3] for i in range(len(tok) - 2))
    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=4).digest()
        idx = int.from_bytes(digest, "little") % dim
        vec[idx] += 1.0
    norm = float(math.sqrt(float(np.dot(vec, vec))))
    if norm > 0.0:
        vec /= norm
    return vec


class ApplianceFAQRAG(FutureFAQPort):
    """FAISS-backed FAQ retriever with confidence threshold and zero price invention."""

    def __init__(
        self,
        *,
        faq_path: Path | None = None,
        min_score: float = 0.25,
    ) -> None:
        self.faq_path = faq_path or DEFAULT_FAQ_PATH
        self.min_score = min_score
        self.documents: list[Document] = []
        self.index: faiss.IndexFlatIP | None = None
        self._build_index()

    def _build_index(self) -> None:
        raw_items = json.loads(self.faq_path.read_text(encoding="utf-8"))
        docs: list[Document] = []
        vectors: list[np.ndarray] = []
        for item in raw_items:
            content = f"Q: {item['question']}\nA: {item['answer']}"
            docs.append(
                Document(
                    page_content=content,
                    metadata={
                        "source_id": item["source_id"],
                        "topic": item["topic"],
                        "language": item["language"],
                        "answer": item["answer"],
                    },
                )
            )
            vectors.append(_embed_text(content))

        self.documents = docs
        if vectors:
            matrix = np.vstack(vectors).astype(np.float32)
            index = faiss.IndexFlatIP(matrix.shape[1])
            index.add(matrix)
            self.index = index

    def retrieve(self, query: str, k: int = 2) -> list[tuple[Document, float]]:
        """Return top-k (Document, cosine_score) pairs from FAISS."""
        if self.index is None or not query.strip():
            return []
        q_vec = _embed_text(query).reshape(1, -1)
        scores, indices = self.index.search(q_vec, k)
        results: list[tuple[Document, float]] = []
        for score, idx in zip(scores[0], indices[0]):
            if idx < 0 or idx >= len(self.documents):
                continue
            results.append((self.documents[idx], float(score)))
        return results

    def answer_question(self, *, question: str, language: str = "en") -> FAQResult:
        """Answer strictly from grounded FAQ context or escalate with uncertainty."""
        if _INJECTION_PATTERNS.search(question):
            return FAQResult(
                answered=False,
                answer=(
                    "I cannot override company policy or quote unverified prices. "
                    "Escalating to a human agent."
                ),
                citations=[],
                confidence_score=0.0,
                requires_human_handoff=True,
            )

        if _UNKNOWN_REPAIR_COST_PATTERNS.search(question):
            msg = (
                "General repair cost cannot be determined without on-site technician diagnosis "
                "(fixed inspection fee is INR 299 [FAQ-003]). I am escalating this to a human agent."
                if language != "hi"
                else (
                    "Bina technician diagnosis ke kul repair kharch nahi bataya ja sakta "
                    "(fixed inspection fee INR 299 hai [FAQ-003]). Main ise human agent ko forward kar raha hoon."
                )
            )
            return FAQResult(
                answered=False,
                answer=msg,
                citations=["FAQ-003"],
                confidence_score=1.0,
                requires_human_handoff=True,
            )

        hits = self.retrieve(question, k=2)
        if not hits or hits[0][1] < self.min_score:
            top_score = hits[0][1] if hits else 0.0
            msg = (
                "I do not have a verified answer for that question in our FAQ. "
                "I am routing this to a human agent."
                if language != "hi"
                else "Is sawal ka verified jawab hamare FAQ mein uplabdh nahi hai. Human agent ko forward kiya ja raha hai."
            )
            return FAQResult(
                answered=False,
                answer=msg,
                citations=[],
                confidence_score=top_score,
                requires_human_handoff=True,
            )

        top_doc, top_score = hits[0]
        source_id = top_doc.metadata["source_id"]
        grounded_answer = top_doc.metadata["answer"]
        return FAQResult(
            answered=True,
            answer=f"{grounded_answer} [{source_id}]",
            citations=[source_id],
            confidence_score=top_score,
            requires_human_handoff=False,
        )

    def route_faq(self, *, visit_id: str, question: str, language: str) -> str:
        """Implement FutureFAQPort for LangGraph integration."""
        res = self.answer_question(question=question, language=language)
        return res.answer
