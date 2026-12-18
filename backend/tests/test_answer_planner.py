"""Tests for AnswerPlanner (app.services.planning.answer_planner)."""
from __future__ import annotations

from app.models.schemas import AnswerPlan, EvidenceItem, NodeType, TaskType
from app.services.planning import answer_planner as planner_mod
from app.services.planning.answer_planner import AnswerPlanner


def _evidence(eid="E1", content="Revenue was 100 crore in Q1.") -> EvidenceItem:
    return EvidenceItem(
        evidence_id=eid, chunk_id=f"chunk_{eid}", document_id="doc_1", page_number=1,
        node_type=NodeType.TEXT, content=content, source_type="text",
    )


def test_plan_no_evidence_returns_unanswerable():
    plan = AnswerPlanner().plan("what is X?", [])
    assert plan.task_type == TaskType.UNANSWERABLE


def test_plan_parses_llm_json(monkeypatch):
    def fake_chat(messages, **kw):
        return '{"task_type": "comparison", "required_operations": ["extract", "compare"], "answer_structure": ["direct_answer", "comparison"]}'

    monkeypatch.setattr(planner_mod, "chat_completion", fake_chat)
    plan = AnswerPlanner().plan("compare Q1 and Q2 revenue", [_evidence()])
    assert plan.task_type == TaskType.COMPARISON
    assert plan.required_operations == ["extract", "compare"]
    assert plan.answer_structure == ["direct_answer", "comparison"]


def test_plan_invalid_task_type_falls_back_to_synthesis(monkeypatch):
    monkeypatch.setattr(
        planner_mod, "chat_completion",
        lambda messages, **kw: '{"task_type": "not_a_real_type", "required_operations": [], "answer_structure": []}',
    )
    plan = AnswerPlanner().plan("q", [_evidence()])
    assert plan.task_type == TaskType.SYNTHESIS


def test_plan_malformed_json_falls_back_to_generic_synthesis_plan(monkeypatch):
    monkeypatch.setattr(planner_mod, "chat_completion", lambda messages, **kw: "not json at all")
    plan = AnswerPlanner().plan("q", [_evidence()])
    assert plan.task_type == TaskType.SYNTHESIS
    assert plan.answer_structure == ["direct_answer"]


def test_plan_on_llm_exception_falls_back(monkeypatch):
    def boom(messages, **kw):
        raise RuntimeError("endpoint down")

    monkeypatch.setattr(planner_mod, "chat_completion", boom)
    plan = AnswerPlanner().plan("q", [_evidence()])
    assert isinstance(plan, AnswerPlan)
    assert plan.task_type == TaskType.SYNTHESIS


def test_plan_uses_injected_plan_fn():
    called = {}

    def fake_plan(query, evidence):
        called["query"] = query
        called["evidence"] = evidence
        return AnswerPlan(task_type=TaskType.CALCULATION, required_operations=["calculate"], answer_structure=["direct_answer"])

    plan = AnswerPlanner(plan_fn=fake_plan).plan("what % increase?", [_evidence()])
    assert plan.task_type == TaskType.CALCULATION
    assert called["query"] == "what % increase?"
