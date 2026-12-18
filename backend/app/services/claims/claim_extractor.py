"""
Claim extraction: splits a draft answer into short, independently checkable
factual claims for ClaimVerifier. Gated by CLAIM_VERIFICATION_ENABLED (there
is no separate "claim extraction" flag — extraction only has a purpose when
verification will consume its output).

Same defensive shape as reranker_service.py/answer_planner.py: a parsing
failure must never break the pipeline. Unlike those, though, "no claims
extracted" from a real, non-trivial answer is itself suspicious (it would
make ClaimVerifier vacuously pass everything), so a parse failure here
returns a SINGLE claim covering the whole answer verbatim rather than an
empty list — verification still runs, just at coarser granularity, instead
of being silently skipped.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Optional, Protocol

from app.core.config import get_settings
from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.prompts import CLAIM_EXTRACTION_SYSTEM_PROMPT, CLAIM_EXTRACTION_TEMPLATE
from app.models.schemas import Claim

logger = get_logger(__name__)

ExtractFn = Callable[[str, str, int], list[Claim]]

# The exact literal fallback string generation_service.GROUNDED_FALLBACK /
# mcp_service.FALLBACK_MESSAGE use. An answer that IS this sentence makes no
# checkable claim, so extraction (and the LLM call it would cost) is skipped.
_NO_ANSWER_SENTINEL = "I don't know based on the available information."


class ClaimExtractorProtocol(Protocol):
    def extract(self, query: str, answer: str) -> list[Claim]: ...


class ClaimExtractor:
    def __init__(self, extract_fn: Optional[ExtractFn] = None, settings=None):
        self._extract_fn = extract_fn or self._llm_extract
        self.settings = settings or get_settings()

    def extract(self, query: str, answer: str) -> list[Claim]:
        stripped = (answer or "").strip()
        if not stripped or stripped == _NO_ANSWER_SENTINEL:
            return []
        max_claims = getattr(self.settings, "max_claims", 20)
        try:
            claims = self._extract_fn(query, stripped, max_claims)
        except Exception:
            logger.exception("Claim extraction failed; verifying the answer as one whole claim.")
            return [Claim(claim_id="C1", text=stripped)]

        if len(claims) > max_claims:
            logger.info("Claim extraction returned %d claims; capping to max_claims=%d.", len(claims), max_claims)
            claims = claims[:max_claims]
        return claims

    def _llm_extract(self, query: str, answer: str, max_claims: int) -> list[Claim]:
        prompt = CLAIM_EXTRACTION_TEMPLATE.format(query=query, answer=answer, max_claims=max_claims)
        raw = chat_completion(
            messages=[
                {"role": "system", "content": CLAIM_EXTRACTION_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=getattr(self.settings, "verification_temperature", 0.0),
            max_tokens=900,
        )
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("Claim extraction response contained no JSON object.")
        data = json.loads(match.group(0))
        raw_claims = data.get("claims")
        if not isinstance(raw_claims, list):
            raise ValueError("Claim extraction JSON missing a 'claims' array.")

        claims: list[Claim] = []
        for i, item in enumerate(raw_claims, start=1):
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            claim_id = str(item.get("claim_id") or f"C{i}")
            claims.append(Claim(claim_id=claim_id, text=text))
        return claims


_claim_extractor: Optional[ClaimExtractor] = None


def get_claim_extractor() -> ClaimExtractor:
    global _claim_extractor
    if _claim_extractor is None:
        _claim_extractor = ClaimExtractor()
    return _claim_extractor
