"""Unit tests for the centralized token-budget allocator (app/core/token_allocator.py).

The allocator is a pure function over counted tokens, so every rule is checked directly:
what is reserved, which evidence goes first, what is never dropped, and that an explicitly
requested answer length is not silently reduced.
"""
from __future__ import annotations

from types import SimpleNamespace

from app.core.token_allocator import Block, allocate, near_duplicates, required_chunk_ids

WINDOW = 8192


def _alloc(blocks, style="auto", **kw):
    args = dict(window=WINDOW, safety_margin=512, headroom=1.0, system_tokens=1200,
                question_tokens=20, template_tokens=100)
    args.update(kw)
    return allocate(blocks=blocks, style=style, **args)


def _b(key, tokens, **kw):
    return Block(key=key, tokens=tokens, rank=kw.pop("rank", key), text=kw.pop("text", f"unique words {key} " * 40), **kw)


def test_everything_kept_when_it_fits():
    out = _alloc([_b(i, 500) for i in range(5)])
    assert out.keep == [0, 1, 2, 3, 4]
    assert out.answer_tokens == 800
    assert out.report["dropped"] == [] and not out.report["answer"]["reduced"]


def test_reserves_are_reported():
    out = _alloc([_b(0, 500)], verification_reserve=300, history_tokens=150, plan_tokens=60)
    r = out.report["reserved"]
    assert r["system"] == 1200 and r["history"] == 150 and r["plan"] == 60 and r["verification"] == 300
    assert out.report["usable"] == WINDOW - 512


def test_observed_case_does_not_collapse_the_answer_and_drops_the_cheap_blocks_first():
    """The 'what is mlops' request: ~8 blocks, a cover page among them, an expansion neighbour
    nobody scored. The cover page and the unscored neighbour go before any real hit, and the
    auto answer keeps at least its floor (the old code gave it 256 and cut the text mid-sentence)."""
    blocks = [
        _b(0, 950), _b(1, 540, page=2, text="O'REILLY Practical MLOps. All rights reserved. ISBN 978"),
        _b(2, 950), _b(3, 950), _b(4, 210, kind="image"), _b(5, 1050),
        _b(6, 900, kind="graph", scored=False), _b(7, 900, kind="graph", scored=False),
    ]
    out = _alloc(blocks, system_tokens=1200, question_tokens=5, template_tokens=150)
    kept = set(out.keep)
    assert out.answer_tokens >= 400
    assert 0 in kept and 2 in kept and 3 in kept       # the strongest evidence survives
    dropped_reasons = {d["key"]: d["reason"] for d in out.report["dropped"]}
    # the unscored expansion neighbours are the cheapest to lose, so they go first -- and are
    # enough here; real hits and the (protected-by-rank) others stay
    assert dropped_reasons == {6: "unscored_expansion", 7: "unscored_expansion"}


def test_front_matter_goes_before_real_hits_when_more_room_is_needed():
    blocks = [_b(0, 1500), _b(1, 540, page=2, text="O'REILLY Practical MLOps. All rights reserved. ISBN 978"),
              _b(2, 1500), _b(3, 1500), _b(4, 1500)]
    out = _alloc(blocks, style="detailed")
    reasons = {d["key"]: d["reason"] for d in out.report["dropped"]}
    assert reasons.get(1) == "front_matter" and {0, 2, 3} <= set(out.keep)


def test_protected_block_outlives_better_ranked_unprotected_ones():
    """Required-fact coverage is checked before removal: block 5 is the only support for a
    required fact, so a higher-ranked block goes first."""
    blocks = [_b(i, 1400) for i in range(5)] + [_b(5, 1400, protected=True)]
    out = _alloc(blocks, style="detailed")
    assert 5 in out.keep
    assert out.report["protected_dropped"] == []


def test_protected_blocks_are_a_last_resort_and_reported():
    blocks = [_b(i, 3000, protected=True) for i in range(4)]
    out = _alloc(blocks, style="detailed")
    assert len(out.keep) < 4 and out.report["protected_dropped"]
    assert "drop_protected" in out.report["levers"]


def test_explicit_style_keeps_its_budget_while_unprotected_evidence_remains():
    blocks = [_b(i, 1300) for i in range(8)]
    out = _alloc(blocks, style="detailed")
    assert out.answer_tokens == 1600
    assert len(out.keep) < 8 and "shrink_answer_explicit" not in out.report["levers"]


def test_explicit_style_shrinks_only_after_evidence_cannot_go_and_never_below_floor():
    out = _alloc([_b(0, 5200, protected=True)], style="detailed")
    assert 900 <= out.answer_tokens < 1600
    assert out.report["answer"]["reduced"] is True


def test_auto_style_shrinks_before_dropping_real_evidence():
    blocks = [_b(i, 1160) for i in range(5)]       # 5800 vs 6360 left after fixed: 560 for the answer
    out = _alloc(blocks, style="auto")
    assert len(out.keep) == 5
    assert 400 <= out.answer_tokens < 800


def test_near_duplicates_are_detected_and_dropped_first():
    same = "the quick brown fox jumps over the lazy dog near the river bank today " * 5
    blocks = [_b(0, 2500, text=same), _b(1, 2500, text=same + " extra"), _b(2, 2500)]
    assert near_duplicates(blocks) == {1: 0}
    out = _alloc(blocks, style="detailed")
    assert 0 in out.keep and 1 not in out.keep


def test_headroom_scales_every_counted_reservation():
    tight = _alloc([_b(i, 900) for i in range(6)], headroom=1.0)
    padded = _alloc([_b(i, 900) for i in range(6)], headroom=1.3)
    assert len(padded.keep) <= len(tight.keep)


def test_never_drops_below_one_block():
    out = _alloc([_b(0, 20000)], style="one_line")
    assert out.keep == [0] and out.report["over_budget"] is True


def test_required_chunk_ids_protects_best_supports_and_both_sides_of_a_conflict():
    manifest = SimpleNamespace(entries=[
        SimpleNamespace(chunk_ids=["a", "b", "c"], conflicting_chunk_ids=[]),
        SimpleNamespace(chunk_ids=["d"], conflicting_chunk_ids=["x", "y"]),
    ])
    assert required_chunk_ids(manifest) == frozenset({"a", "b", "d", "x", "y"})
    assert required_chunk_ids(None) == frozenset()
