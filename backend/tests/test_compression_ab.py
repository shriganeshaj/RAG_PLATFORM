from scripts.run_compression_ab import decide, summarize


def _item(faith, rel, before, after, violations=None, cite=None):
    return {
        "id": "x", "faithfulness": faith, "answer_relevance": rel,
        "must_not_claim_violations": violations or [], "source_hit": True,
        "citation": cite, "latency_ms": {"generation_ms": 1000},
        "compression": {"tokens_before": before, "tokens_after": after},
    }


def test_summarize_aggregates_quality_and_token_savings():
    s = summarize([_item(0.9, 0.8, 1000, 600), _item(0.7, 0.8, 1000, 800), {"id": "e", "error": "boom"}])
    assert s["items"] == 2 and s["errors"] == 1
    assert s["faithfulness"] == 0.8 and s["answer_relevance"] == 0.8
    assert s["token_savings"] == 0.3            # 2000 -> 1400 tokens


def _arm(faith, rel, savings, violations=0, recall=None):
    return {
        "faithfulness": faith, "answer_relevance": rel, "token_savings": savings,
        "must_not_claim_violations": violations, "citation_recall": recall,
    }


def test_keep_requires_savings_with_no_quality_drop():
    base = _arm(0.90, 0.85, 0.0)
    assert decide(base, _arm(0.89, 0.85, 0.30), 0.02, 0.10)["decision"] == "KEEP"


def test_any_quality_drop_beyond_tolerance_means_drop_even_with_big_savings():
    base = _arm(0.90, 0.85, 0.0, recall=1.0)
    for worse in (_arm(0.80, 0.85, 0.5), _arm(0.90, 0.70, 0.5), _arm(0.90, 0.85, 0.5, recall=0.5),
                  _arm(0.90, 0.85, 0.5, violations=1)):
        assert decide(base, worse, 0.02, 0.10)["decision"] == "DROP"


def test_negligible_savings_means_drop_even_if_quality_is_unchanged():
    d = decide(_arm(0.9, 0.8, 0.0), _arm(0.9, 0.8, 0.03), 0.02, 0.10)
    assert d["decision"] == "DROP" and "saves only" in d["reasons"][0]
