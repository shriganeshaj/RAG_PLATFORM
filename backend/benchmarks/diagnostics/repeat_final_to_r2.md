# Diagnosis: final-default-r2

76 questions (63 answerable, 13 unanswerable; 63 with gold evidence indexed, 0 without).

## Gold evidence funnel

| Stage | Gold fact coverage | Change vs previous |
|---|---|---|
| candidates | 0.841 | — |
| reranking | 0.929 | 0.087 |
| context | 0.929 | 0.000 |
| answer | 0.944 | 0.016 |

## Failure classes (gold labels only)

| First stage that explains it | Class | Questions | Examples |
|---|---|---|---|
| hybrid_fusion | retrieval_miss | 5 | cs-14, ml-12, ml-16, rp-13, rp-17 |
| generation | answered_unanswerable | 2 | ml-17, rp-19 |

## Gold metrics

- answer_accuracy: 0.921
- answer_fact_recall: 0.944
- candidate_fact_coverage: 0.841
- rerank_fact_coverage: 0.929
- context_recall: 0.929
- citation_precision: 0.759
- false_abstention_rate: 0.000
- hallucinated_answer_rate: 0.154
- correct_abstention_rate: 0.846

## LLM-judge scores (an opinion, not gold)

- judge_faithfulness: 0.998
- judge_answer_relevance: 0.996
- judge_context_precision: 0.503
- judge_context_recall: 0.992
- judge >= 0.9 faithful but wrong by gold labels: 5 answer(s)

Citation flags: none. Evaluator failures: 0.

# Comparison: final-default-r2 vs final-default

Verdict: **no_regression_detected**. 36 paired questions; comparable: True.

## Gold metrics (95% CI at family-corrected alpha 0.00071 per metric)

| Metric | Stage | Baseline | Current | Delta | CI | Verdict |
|---|---|---|---|---|---|---|
| cand_fact_coverage | hybrid_fusion | 0.773 | 0.773 | +0.000 | [+0.000, +0.000] | no significant change |
| cand_recall | hybrid_fusion | 0.760 | 0.760 | +0.000 | [+0.000, +0.000] | no significant change |
| cand_hit_rate | hybrid_fusion | 0.849 | 0.849 | +0.000 | [+0.000, +0.000] | no significant change |
| cand_mrr | hybrid_fusion | 0.727 | 0.727 | +0.000 | [+0.000, +0.000] | no significant change |
| cand_ndcg | hybrid_fusion | 0.707 | 0.707 | +0.000 | [+0.000, +0.000] | no significant change |
| rerank_fact_coverage | reranking | 0.879 | 0.879 | +0.000 | [+0.000, +0.000] | no significant change |
| rerank_recall | reranking | 0.866 | 0.866 | +0.000 | [+0.000, +0.000] | no significant change |
| rerank_mrr | reranking | 0.874 | 0.889 | +0.015 | [+0.000, +0.091] | no significant change |
| rerank_ndcg | reranking | 0.845 | 0.853 | +0.009 | [-0.004, +0.041] | no significant change |
| context_recall | context_construction | 0.879 | 0.879 | +0.000 | [+0.000, +0.000] | no significant change |
| answer_fact_recall | generation | 0.909 | 0.909 | +0.000 | [+0.000, +0.000] | no significant change |
| answer_correct | generation | 0.879 | 0.879 | +0.000 | [+0.000, +0.000] | no significant change |
| citation_precision | citation_validation | 0.719 | 0.723 | +0.005 | [-0.020, +0.032] | no significant change |
| citation_recall | citation_validation | 0.864 | 0.864 | +0.000 | [+0.000, +0.000] | no significant change |

## LLM-judge scores (reported, never used to call a regression)

| Metric | Delta | CI |
|---|---|---|
| judge_faithfulness | +0.000 | [+0.000, +0.000] |
| judge_answer_relevance | +0.008 | [+0.000, +0.023] |
| judge_context_precision | +0.011 | [-0.012, +0.037] |
| judge_context_recall | +0.000 | [+0.000, +0.000] |

## Latency (per-question stage timings)

| Key | Stage | Baseline p95 ms | Current p95 ms | Ratio | Verdict |
|---|---|---|---|---|---|
| retrieval_vector_search_ms | dense_retrieval | 27 | 28 | 1.057 | ok |
| retrieval_query_embedding_ms | embedding | 267 | 241 | 0.901 | ok |
| evaluation_ms | evaluation | 11526 | 3540 | 0.307 | ok |
| generation_ms | generation | 23644 | 22814 | 0.965 | ok |
| retrieval_fusion_ms | hybrid_fusion | 1 | 1 | 0.941 | ok |
| rerank_ms | reranking | 13300 | 6294 | 0.473 | ok |
| retrieval_ms | retrieval | 1391 | 1913 | 1.375 | ok |
| retrieval_bm25_search_ms | sparse_retrieval | 59 | 73 | 1.222 | ok |

0 latency regression(s) flagged.
