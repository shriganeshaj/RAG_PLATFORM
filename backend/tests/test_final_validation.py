"""Final-response validation: PASS / REPAIRED / PARTIAL / ABSTAIN decides what ships."""
from types import SimpleNamespace

from app.api.chat import _validation_abstain_response
from app.models.schemas import (
    ChatRequest, ClaimVerification, EvidenceItem, ExecutionMode, GroundingInfo, NodeType, SupportType,
)
from app.services.claims.grounding import build_grounding_info
from app.services.claims.pipeline import run_claim_verification_pipeline
from app.services.claims.validation import (
    ABSTAIN_REASON, UNVERIFIED_MESSAGE, Verdict, abstained, apply_validation, decide,
    validate_citations,
)
from app.services.workflow.graph import route_after_align
from app.services.workflow.nodes import align_citations_node_factory

SETTINGS = SimpleNamespace(
    validation_enabled=True, validation_min_support_rate=0.7, validation_abstain_on_contradiction=True,
)


def _ev(eid="E1"):
    return EvidenceItem(
        evidence_id=eid, chunk_id=f"c_{eid}", document_id="d", page_number=1,
        node_type=NodeType.TEXT, content="Revenue was 100 crore.", source_type="text",
    )


def _cv(cid, supported=True, kind=None, text=None):
    kind = kind or (SupportType.DIRECT if supported else SupportType.UNSUPPORTED)
    return ClaimVerification(
        claim_id=cid, claim_text=text or f"claim {cid}", supported=supported,
        support_type=kind, evidence_ids=["E1"] if supported else [], confidence=0.9,
    )


def _grounding(verifs, repairs=0, evidence=None):
    return build_grounding_info(
        verifications=verifs, evidence=evidence if evidence is not None else [_ev()],
        task_type=None, repair_attempts=repairs,
    )


# -- the verdict rules ------------------------------------------------------

def test_all_supported_passes_unchanged():
    out = decide("Revenue was 100 crore [E1].", _grounding([_cv("1"), _cv("2")]), SETTINGS)
    assert out.verdict is Verdict.PASS and out.answer == "Revenue was 100 crore [E1]."


def test_no_checkable_claims_passes():
    out = decide("Hello! Happy to help.", _grounding([]), SETTINGS)
    assert out.verdict is Verdict.PASS and "no checkable claims" in out.reason


def test_supported_after_repair_is_reported_as_repaired():
    out = decide("Fixed answer [E1].", _grounding([_cv("1")], repairs=1), SETTINGS)
    assert out.verdict is Verdict.REPAIRED


def test_mostly_supported_ships_with_an_explicit_not_verified_note():
    verifs = [_cv(str(i)) for i in range(4)] + [_cv("x", supported=False, text="Revenue was 500 crore")]
    out = decide("Five statements [E1].", _grounding(verifs), SETTINGS)       # 4/5 = 0.8 >= 0.7
    assert out.verdict is Verdict.PARTIAL
    assert "Not verified against the sources" in out.answer and "Revenue was 500 crore" in out.answer
    assert out.answer.startswith("Five statements [E1].")                      # the draft is kept


def test_too_few_supported_claims_abstains():
    verifs = [_cv("1"), _cv("2", False), _cv("3", False)]                      # 1/3
    out = decide("Draft", _grounding(verifs), SETTINGS)
    assert out.verdict is Verdict.ABSTAIN and out.answer == UNVERIFIED_MESSAGE
    assert "1/3" in out.reason and len(out.unverified_claims) == 2


def test_one_contradicted_claim_abstains_even_at_a_high_support_rate():
    verifs = [_cv(str(i)) for i in range(9)] + [_cv("bad", False, SupportType.CONTRADICTED)]
    out = decide("Draft", _grounding(verifs), SETTINGS)                        # 9/10 = 0.9
    assert out.verdict is Verdict.ABSTAIN and "contradict" in out.reason
    relaxed = SimpleNamespace(**{**vars(SETTINGS), "validation_abstain_on_contradiction": False})
    assert decide("Draft", _grounding(verifs), relaxed).verdict is Verdict.PARTIAL


def test_thresholds_are_configurable():
    verifs = [_cv("1"), _cv("2", False)]                                       # 0.5
    strict = SimpleNamespace(**{**vars(SETTINGS), "validation_min_support_rate": 0.9})
    lenient = SimpleNamespace(**{**vars(SETTINGS), "validation_min_support_rate": 0.4})
    assert decide("d", _grounding(verifs), strict).verdict is Verdict.ABSTAIN
    assert decide("d", _grounding(verifs), lenient).verdict is Verdict.PARTIAL


# -- citation validation ----------------------------------------------------

def test_markers_that_name_no_evidence_are_removed_and_counted():
    cleaned, removed = validate_citations("Rev was 100 [E1] and tax 5 [E9] .", {"E1", "E2"})
    assert removed == 1 and "[E9]" not in cleaned and "[E1]" in cleaned
    assert cleaned == "Rev was 100 [E1] and tax 5."


def test_decide_records_invalid_citations_on_a_passing_answer():
    out = decide("Fact [E1][E7].", _grounding([_cv("1")]), SETTINGS)
    assert out.verdict is Verdict.PASS and out.invalid_citations_removed == 1
    assert "[E7]" not in out.answer


# -- applying it ------------------------------------------------------------

def test_apply_validation_records_the_verdict_and_swaps_the_answer_on_abstain():
    g = _grounding([_cv("1", False), _cv("2", False)])
    answer, g = apply_validation("unsafe draft", g, SETTINGS)
    assert answer == UNVERIFIED_MESSAGE and abstained(g)
    assert g.verdict == "abstain" and g.verdict_reason and g.unverified_claims


def test_validation_can_be_switched_off_and_is_a_noop_without_grounding():
    g = _grounding([_cv("1", False)])
    off = SimpleNamespace(validation_enabled=False)
    answer, g2 = apply_validation("draft", g, off)
    assert answer == "draft" and g2.verdict == ""
    assert apply_validation("draft", None, SETTINGS) == ("draft", None)


# -- through the real claim pipeline ---------------------------------------

class _Extractor:
    def extract(self, query, answer):
        return [SimpleNamespace(claim_id="1", text=answer)]


class _Verifier:
    """Supports a claim only when the answer text contains 'GOOD'."""
    def verify(self, claims, evidence):
        return [_cv(c.claim_id, supported="GOOD" in c.text, text=c.text) for c in claims]


class _Repairer:
    def repair(self, query, answer, evidence, verifications):
        return "GOOD repaired answer [E1]"


class _Aligner:
    def align_per_claim(self, answer, evidence, verifications):
        return answer, []


def _run(answer, repair_enabled, settings=SETTINGS):
    return run_claim_verification_pipeline(
        query="q", answer=answer, evidence=[_ev()], answer_plan=None,
        claim_extractor=_Extractor(), claim_verifier=_Verifier(), answer_repairer=_Repairer(),
        citation_aligner=_Aligner(), max_repair_attempts=1, repair_enabled=repair_enabled,
        citation_alignment_enabled=False, settings=settings,
    )


def test_pipeline_ships_the_repaired_answer_when_repair_fixes_it():
    r = _run("bad claim [E1]", repair_enabled=True)
    assert r.grounding.verdict == "repaired" and r.answer == "GOOD repaired answer [E1]"


def test_pipeline_abstains_when_nothing_can_fix_the_draft():
    r = _run("bad claim [E1]", repair_enabled=False)
    assert r.grounding.verdict == "abstain" and r.answer == UNVERIFIED_MESSAGE


def test_pipeline_passes_a_good_draft_untouched():
    r = _run("GOOD fact [E1]", repair_enabled=True)
    assert r.grounding.verdict == "pass" and r.answer == "GOOD fact [E1]"


# -- the API response -------------------------------------------------------

class _Obs:
    def __init__(self):
        self.finalized = None

    def finalize_trace(self, trace_id, answer, blocked, **k):
        self.finalized = (answer, blocked)


def test_abstention_response_has_no_sources_and_an_explicit_reason():
    g = _grounding([_cv("1", False)])
    answer, g = apply_validation("draft", g, SETTINGS)
    obs = _Obs()
    req = ChatRequest(query="q", collection_id="c", mode=ExecutionMode.SYNC)
    resp = _validation_abstain_response("t", req, answer, g, {}, obs)
    assert resp.answer == UNVERIFIED_MESSAGE and resp.sources == []
    assert resp.no_answer_reason == ABSTAIN_REASON and resp.blocked is False
    assert resp.grounding.verdict == "abstain"
    assert obs.finalized == (UNVERIFIED_MESSAGE, False)


# -- the LangGraph backend --------------------------------------------------

class _SpanObs:
    def start_span(self, *a, **k): pass
    def end_span(self, *a, **k): pass


def test_langgraph_align_node_applies_the_verdict_and_routes_to_abstain():
    node = align_citations_node_factory(_Aligner(), _SpanObs(), SETTINGS)
    state = {
        "trace_id": "t", "answer": "bad draft", "evidence": [_ev()],
        "claim_verifications": [_cv("1", False), _cv("2", False)], "repair_count": 0, "latency": {},
    }
    update = node(state)
    assert update["answer"] == UNVERIFIED_MESSAGE
    assert update["grounding"].verdict == "abstain"
    assert route_after_align({**state, **update}) == "abstain"

    good = node({**state, "answer": "fine [E1]", "claim_verifications": [_cv("1")]})
    assert good["grounding"].verdict == "pass"
    assert route_after_align({**state, **good}) == "evaluate"


# -- honest "the sources don't say" statements are not factual claims ----------

def test_disclaimers_are_recognised_but_real_facts_and_real_negations_are_not():
    from app.services.claims.validation import is_disclaimer

    for text in (
        "The provided evidence does not contain information regarding his salary",
        "There is insufficient evidence to determine his salary",
        "The retrieved passages do not state the date",
        "His salary is not provided in the documents",
    ):
        assert is_disclaimer(text), text
    for text in (
        "John McCarthy coined the term in 1956",
        "Revenue does not include tax",            # a claim about revenue, not about the sources
        "The Dartmouth Conference was not held in 1955",
        "The data is not normalised",
    ):
        assert not is_disclaimer(text), text


def test_an_honest_disclaimer_does_not_downgrade_a_fully_supported_answer():
    verifs = [
        _cv("1", text="John McCarthy coined the term in 1956"),
        _cv("2", supported=False, text="The provided evidence does not contain information regarding his salary"),
    ]
    out = decide("McCarthy coined it in 1956 [E1]. The evidence does not say his salary.", _grounding(verifs), SETTINGS)
    assert out.verdict is Verdict.PASS                      # not PARTIAL, not ABSTAIN
    assert "Not verified" not in out.answer


def test_a_real_unsupported_claim_next_to_a_disclaimer_is_still_caught():
    verifs = [
        _cv("1", supported=False, text="He was paid 50,000 dollars"),
        _cv("2", supported=False, text="The evidence does not contain his salary"),
    ]
    out = decide("draft", _grounding(verifs), SETTINGS)     # 0/1 checkable supported
    assert out.verdict is Verdict.ABSTAIN and out.unverified_claims == ["He was paid 50,000 dollars"]
