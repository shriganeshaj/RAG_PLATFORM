"""
Retrieval planning: classifies a query into a RetrievalPlan BEFORE any
retrieval happens (unlike AnswerPlanner, which runs after retrieval and can
therefore only shape generation). Gated by RETRIEVAL_ROUTING_ENABLED.

Same defensive shape as every other LLM-judged service in this codebase: a
classification failure falls back to the safest default (RetrievalPlan(),
i.e. task_type=SYNTHESIS / retrieval_strategy=STANDARD) rather than raising
— retrieval must never fail because planning did.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Optional, Protocol

from app.core.config import get_settings
from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.prompts import (
    MULTI_HOP_SYSTEM_PROMPT,
    MULTI_HOP_TEMPLATE,
    RETRIEVAL_PLANNER_SYSTEM_PROMPT,
    RETRIEVAL_PLANNER_TEMPLATE,
)
from app.models.schemas import RetrievalPlan, RetrievalRoutingStrategy, RetrievedChunk, TaskType
from app.services.retrieval.subqueries import MAX_SUBQUERIES

logger = get_logger(__name__)

PlanFn = Callable[[str], RetrievalPlan]

_VALID_TASK_TYPES = {t.value for t in TaskType}
_VALID_STRATEGIES = {s.value for s in RetrievalRoutingStrategy}


class RetrievalPlannerProtocol(Protocol):
    def plan(self, query: str) -> RetrievalPlan: ...


class RetrievalPlanner:
    def __init__(self, plan_fn: Optional[PlanFn] = None, settings=None):
        self._plan_fn = plan_fn or self._llm_plan
        self.settings = settings or get_settings()

    def plan(self, query: str) -> RetrievalPlan:
        if not (query or "").strip():
            return RetrievalPlan()
        try:
            return self._plan_fn(query)
        except Exception:
            logger.exception("Retrieval planning failed; falling back to standard retrieval.")
            return RetrievalPlan()

    def _llm_plan(self, query: str) -> RetrievalPlan:
        prompt = RETRIEVAL_PLANNER_TEMPLATE.format(query=query)
        raw = chat_completion(
            messages=[
                {"role": "system", "content": RETRIEVAL_PLANNER_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=getattr(self.settings, "verification_temperature", 0.0),
            max_tokens=350,
        )
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("Retrieval planner response contained no JSON object.")
        data = json.loads(match.group(0))

        task_type_raw = data.get("task_type")
        task_type = TaskType(task_type_raw) if task_type_raw in _VALID_TASK_TYPES else TaskType.SYNTHESIS

        strategy_raw = data.get("retrieval_strategy")
        strategy = (
            RetrievalRoutingStrategy(strategy_raw) if strategy_raw in _VALID_STRATEGIES
            else RetrievalRoutingStrategy.STANDARD
        )

        comparison_entities = data.get("comparison_entities")
        if not isinstance(comparison_entities, list):
            comparison_entities = []
        calculation_required_values = data.get("calculation_required_values")
        if not isinstance(calculation_required_values, list):
            calculation_required_values = []
        sub_questions = data.get("sub_questions")
        if not isinstance(sub_questions, list):
            sub_questions = []
        calculation_operation = data.get("calculation_operation")
        if not isinstance(calculation_operation, str) or not calculation_operation.strip():
            calculation_operation = None

        # A "dual_entity" strategy needs at least 2 named subjects to be
        # useful — with fewer than 2, a second, targeted retrieval has
        # nothing to target, so fall back to STANDARD rather than
        # pretending the strategy applies.
        if strategy == RetrievalRoutingStrategy.DUAL_ENTITY and len(comparison_entities) < 2:
            strategy = RetrievalRoutingStrategy.STANDARD

        return RetrievalPlan(
            task_type=task_type,
            retrieval_strategy=strategy,
            requires_multi_hop=bool(data.get("requires_multi_hop", False)),
            requires_calculation=bool(data.get("requires_calculation", False)),
            requires_multimodal=bool(data.get("requires_multimodal", False)),
            requires_document_summary=bool(data.get("requires_document_summary", False)),
            comparison_entities=[str(e) for e in comparison_entities[:MAX_SUBQUERIES]],
            sub_queries=[str(q).strip() for q in sub_questions[:MAX_SUBQUERIES] if str(q).strip()],
            calculation_operation=calculation_operation,
            calculation_required_values=[str(v) for v in calculation_required_values],
        )


_retrieval_planner: Optional[RetrievalPlanner] = None


def get_retrieval_planner() -> RetrievalPlanner:
    global _retrieval_planner
    if _retrieval_planner is None:
        _retrieval_planner = RetrievalPlanner()
    return _retrieval_planner


NextHopFn = Callable[[str, list[RetrievedChunk]], str]


class MultiHopPlanner:
    """Decides the SECOND hop's search query for a MULTI_HOP retrieval plan
    (services/retrieval/planned_retrieval.py calls this — never more than
    once per request, so a multi-hop query is at most 2 retrieval passes
    total, per MAX_RETRIEVAL_HOPS). A failure or an empty verdict means
    "no second hop" — hop 1's results are used as-is, never blocking the
    pipeline."""

    def __init__(self, next_hop_fn: Optional[NextHopFn] = None, settings=None):
        self._next_hop_fn = next_hop_fn or self._llm_next_hop
        self.settings = settings or get_settings()

    def next_hop_query(self, query: str, chunks: list[RetrievedChunk]) -> str:
        if not chunks:
            return ""
        try:
            return self._next_hop_fn(query, chunks)
        except Exception:
            logger.exception("Multi-hop planning failed; using hop-1 evidence only.")
            return ""

    def _llm_next_hop(self, query: str, chunks: list[RetrievedChunk]) -> str:
        # The bridge to the next hop (a pager group, a team name, a product code) is
        # usually a detail in the MIDDLE of a passage, not its first sentence. The
        # old preview showed 200 characters of each of 8 chunks, which cut exactly
        # that detail off; fewer chunks at more length shows it.
        preview = "\n".join(
            f"- [{getattr(c, 'document_name', '') or getattr(c, 'document_id', '')}] "
            f"{' '.join(c.display_text.split())[:600]}"
            for c in chunks[:5]
        )
        prompt = MULTI_HOP_TEMPLATE.format(query=query, evidence_preview=preview)
        raw = chat_completion(
            messages=[
                {"role": "system", "content": MULTI_HOP_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=getattr(self.settings, "verification_temperature", 0.0),
            max_tokens=200,
        )
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("Multi-hop planner response contained no JSON object.")
        data = json.loads(match.group(0))
        if not data.get("needs_second_hop"):
            return ""
        return str(data.get("second_hop_query") or "").strip()


_multi_hop_planner: Optional[MultiHopPlanner] = None


def get_multi_hop_planner() -> MultiHopPlanner:
    global _multi_hop_planner
    if _multi_hop_planner is None:
        _multi_hop_planner = MultiHopPlanner()
    return _multi_hop_planner
