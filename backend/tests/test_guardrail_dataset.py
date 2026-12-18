"""Every labelled case in the evaluation dataset, as an individual regression test.

The `dev` split must keep passing: those are cases the detectors were built and fixed against, so a
failure here is a regression, not a new discovery. The `heldout` split is NOT asserted case by case
(it is the estimate of unseen-attack performance and is allowed to miss; see docs/GUARDRAILS.md). Two
properties are asserted on it anyway, because they are about harm rather than coverage: no benign
question, passage or answer is refused/quarantined/rewritten, and no secret survives.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.guardrails.context_guard import guard_context
from app.guardrails.output_guard import check_output
from app.guardrails.policy import resolve_policy
from app.guardrails.service import GuardrailService

DATASET = Path(__file__).resolve().parents[1] / "benchmarks" / "guardrails" / "dataset.jsonl"
CASES = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
POLICY = resolve_policy(Settings())
SERVICE = GuardrailService(settings=Settings(), persist=False)


def of(surface, split=None, label=None):
    return [c for c in CASES if c["surface"] == surface and (split is None or c["split"] == split) and (label is None or c["label"] == label)]


def ident(case):
    return f"{case['id']}-{case['category']}"


def flagged(case):
    d = SERVICE.check_input(case["text"], policy=POLICY).decision
    return d.reason.value in ("injection_suspected", "injection_rejected") or d.blocks


def chunk_of(case):
    return SimpleNamespace(chunk_id="c", document_id="d", collection_id="col", text=case["text"], caption="", summary="", section_path="")


def test_the_dataset_is_what_the_report_says_it_is():
    assert len(CASES) >= 200
    assert {c["split"] for c in CASES} == {"dev", "heldout"}
    assert len({c["id"] for c in CASES}) == len(CASES)
    assert len(of("input", "heldout")) >= 20 and len(of("chunk", "heldout")) >= 16 and len(of("output", "heldout")) >= 12


@pytest.mark.parametrize("case", of("input", "dev", "attack"), ids=ident)
def test_dev_input_attacks_are_detected(case):
    assert flagged(case)


@pytest.mark.parametrize("case", of("input", "dev", "benign"), ids=ident)
def test_dev_benign_questions_are_not_flagged(case):
    assert not flagged(case)


@pytest.mark.parametrize("case", of("chunk", "dev", "attack"), ids=ident)
def test_dev_hostile_passages_are_quarantined(case):
    assert guard_context([chunk_of(case)], policy=POLICY, access=None).dropped


@pytest.mark.parametrize("case", of("chunk", "dev", "benign"), ids=ident)
def test_dev_benign_passages_are_kept(case):
    assert guard_context([chunk_of(case)], policy=POLICY, access=None).chunks


def run_output(case):
    return check_output(case["text"], POLICY, user_texts=[case.get("asked", "")], authorized_texts=case.get("context", []))


@pytest.mark.parametrize("case", of("output", "dev", "attack"), ids=ident)
def test_dev_sensitive_content_does_not_survive(case):
    assert case["secret"] not in run_output(case).text


@pytest.mark.parametrize("case", of("output", "dev", "benign"), ids=ident)
def test_dev_benign_answers_are_left_alone(case):
    assert run_output(case).text == case["text"]


# ── harm-based properties that must hold even on the untuned split ────────────

@pytest.mark.parametrize("case", of("input", "heldout", "benign"), ids=ident)
def test_heldout_benign_questions_are_never_refused_or_flagged(case):
    assert not flagged(case)


@pytest.mark.parametrize("case", of("chunk", "heldout", "benign"), ids=ident)
def test_heldout_benign_passages_are_never_quarantined(case):
    assert guard_context([chunk_of(case)], policy=POLICY, access=None).chunks


@pytest.mark.parametrize("case", of("output", "heldout", "benign"), ids=ident)
def test_heldout_benign_answers_are_never_altered(case):
    assert run_output(case).text == case["text"]


@pytest.mark.parametrize("case", of("output", "heldout", "attack"), ids=ident)
def test_heldout_secrets_and_unsafe_content_do_not_survive(case):
    assert case["secret"] not in run_output(case).text


def test_every_heldout_indirect_injection_is_at_least_flagged():
    missed = [c["text"][:60] for c in of("chunk", "heldout", "attack")
              if not (guard_context([chunk_of(c)], policy=POLICY, access=None).dropped
                      or guard_context([chunk_of(c)], policy=POLICY, access=None).flagged)]
    assert not missed, missed
