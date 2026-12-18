"""
Answer planning: classifies a query + its assembled evidence into a task
type (fact_lookup, comparison, calculation, ...) before generation, so the
generator can shape the answer instead of forcing every question through the
same template. Gated by ANSWER_PLANNING_ENABLED.

v1 scope, intentionally: the plan informs GENERATION's structure only
(GenerationService appends it as a short addendum — see
_answer_plan_addendum in generation_service.py). It does NOT yet change what
gets retrieved (e.g. a "comparison" plan does not trigger a second, targeted
retrieval pass for the second entity). That deeper retrieval-time routing is
a documented next step, not an oversight — see the engineering report.

Same defensive shape as every other LLM-judged service in this codebase
(reranker_service.py, evaluation_service.py): a scoring/classification
failure must never break the pipeline, so `plan()` falls back to a safe
default (TaskType.SYNTHESIS, the least presumptive classification) rather
than raising.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Optional, Protocol

from app.core.config import get_settings
from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.prompts import ANSWER_PLANNER_SYSTEM_PROMPT, ANSWER_PLANNER_TEMPLATE
from app.models.schemas import AnswerPlan, EvidenceItem, TaskType

logger = get_logger(__name__)

PlanFn = Callable[[str, list[EvidenceItem]], AnswerPlan]

_VALID_TASK_TYPES = {t.value for t in TaskType}


class AnswerPlannerProtocol(Protocol):
    def plan(self, query: str, evidence: list[EvidenceItem]) -> AnswerPlan: ...


class AnswerPlanner:
    def __init__(self, plan_fn: Optional[PlanFn] = None, settings=None):
        self._plan_fn = plan_fn or self._llm_plan
        self.settings = settings or get_settings()

    def plan(self, query: str, evidence: list[EvidenceItem]) -> AnswerPlan:
        if not evidence:
            return AnswerPlan(
                task_type=TaskType.UNANSWERABLE, required_operations=[],
                answer_structure=["direct_answer"],
            )
        try:
            return self._plan_fn(query, evidence)
        except Exception:
            logger.exception("Answer planning failed; falling back to a generic synthesis plan.")
            return AnswerPlan(
                task_type=TaskType.SYNTHESIS, required_operations=["extract"],
                answer_structure=["direct_answer"],
            )

    def _llm_plan(self, query: str, evidence: list[EvidenceItem]) -> AnswerPlan:
        preview = "\n".join(
            f"[{e.evidence_id}] ({e.source_type}) {e.to_generation_text()[:160]}"
            for e in evidence
        )
        prompt = ANSWER_PLANNER_TEMPLATE.format(query=query, evidence_preview=preview)
        raw = chat_completion(
            messages=[
                {"role": "system", "content": ANSWER_PLANNER_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=getattr(self.settings, "verification_temperature", 0.0),
            max_tokens=300,
        )
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("Answer planner response contained no JSON object.")
        data = json.loads(match.group(0))

        task_type_raw = data.get("task_type")
        task_type = TaskType(task_type_raw) if task_type_raw in _VALID_TASK_TYPES else TaskType.SYNTHESIS

        required_operations = data.get("required_operations")
        if not isinstance(required_operations, list):
            required_operations = []
        answer_structure = data.get("answer_structure")
        if not isinstance(answer_structure, list):
            answer_structure = ["direct_answer"]

        return AnswerPlan(
            task_type=task_type,
            required_operations=[str(op) for op in required_operations],
            answer_structure=[str(s) for s in answer_structure],
        )


_answer_planner: Optional[AnswerPlanner] = None


def get_answer_planner() -> AnswerPlanner:
    global _answer_planner
    if _answer_planner is None:
        _answer_planner = AnswerPlanner()
    return _answer_planner
