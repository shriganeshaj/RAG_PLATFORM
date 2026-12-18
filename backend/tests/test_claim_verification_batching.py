"""Claim verification in parallel batches: same verdicts, less wall-clock, and a
failed call costs only its own claims."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from app.models.schemas import Claim, ClaimVerification, EvidenceItem, NodeType, SupportType
from app.services.claims.claim_verifier import ClaimVerifier


def _evidence():
    return [EvidenceItem(evidence_id="E1", chunk_id="c1", document_id="d", page_number=1, node_type=NodeType.TEXT,
                         content="text", source_type="text")]


def _claims(n):
    return [Claim(claim_id=f"C{i}", text=f"claim {i}") for i in range(1, n + 1)]


def _supported(claim):
    return ClaimVerification(claim_id=claim.claim_id, claim_text=claim.text, supported=True,
                             support_type=SupportType.DIRECT, evidence_ids=["E1"], confidence=0.9)


def _settings(**kw):
    return SimpleNamespace(**{"claim_verification_threshold": 0.5, "claim_verify_batch_size": 4, **kw})


def test_a_small_answer_is_verified_in_one_call_as_before():
    calls = []
    verifier = ClaimVerifier(verify_fn=lambda cs, ev: calls.append(len(cs)) or [_supported(c) for c in cs], settings=_settings())
    out = verifier.verify(_claims(4), _evidence())
    assert calls == [4] and len(out) == 4


def test_a_large_answer_is_split_into_batches_and_every_claim_keeps_its_verdict_in_order():
    sizes = []
    verifier = ClaimVerifier(verify_fn=lambda cs, ev: sizes.append(len(cs)) or [_supported(c) for c in cs],
                             settings=_settings())
    out = verifier.verify(_claims(10), _evidence())
    assert sorted(sizes) == [2, 4, 4]
    assert [v.claim_id for v in out] == [f"C{i}" for i in range(1, 11)]
    assert all(v.supported for v in out)


def test_batches_run_concurrently():
    in_flight, peak, lock = 0, 0, threading.Lock()

    def slow(cs, ev):
        nonlocal in_flight, peak
        with lock:
            in_flight += 1
            peak = max(peak, in_flight)
        time.sleep(0.15)
        with lock:
            in_flight -= 1
        return [_supported(c) for c in cs]

    verifier = ClaimVerifier(verify_fn=slow, settings=_settings())
    started = time.perf_counter()
    verifier.verify(_claims(12), _evidence())          # 3 batches of 4
    elapsed = time.perf_counter() - started
    assert peak == 3 and elapsed < 0.40, f"3 x 150 ms should overlap, took {elapsed:.2f}s"


def test_a_failed_batch_marks_only_its_own_claims_ambiguous():
    def flaky(cs, ev):
        if cs[0].claim_id == "C5":
            raise RuntimeError("endpoint hiccup")
        return [_supported(c) for c in cs]

    out = ClaimVerifier(verify_fn=flaky, settings=_settings()).verify(_claims(12), _evidence())
    by_id = {v.claim_id: v for v in out}
    for cid in ("C5", "C6", "C7", "C8"):
        assert not by_id[cid].supported and by_id[cid].support_type == SupportType.AMBIGUOUS
    for cid in ("C1", "C4", "C9", "C12"):
        assert by_id[cid].supported


def test_batching_is_off_for_settings_that_do_not_define_it():
    sizes = []
    legacy = SimpleNamespace(claim_verification_threshold=0.5)
    ClaimVerifier(verify_fn=lambda cs, ev: sizes.append(len(cs)) or [_supported(c) for c in cs],
                  settings=legacy).verify(_claims(12), _evidence())
    assert sizes == [12]
