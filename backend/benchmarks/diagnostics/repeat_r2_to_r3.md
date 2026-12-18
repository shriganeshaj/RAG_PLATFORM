# Diagnosis: final-default-r3

76 questions (63 answerable, 13 unanswerable; 63 with gold evidence indexed, 0 without).

## Gold evidence funnel

| Stage | Gold fact coverage | Change vs previous |
|---|---|---|
| candidates | 0.849 | — |
| reranking | 0.936 | 0.087 |
| context | 0.936 | 0.000 |
| answer | 0.952 | 0.016 |

## Failure classes (gold labels only)

| First stage that explains it | Class | Questions | Examples |
|---|---|---|---|
| hybrid_fusion | retrieval_miss | 4 | cs-14, ml-12, rp-13, rp-17 |
| generation | answered_unanswerable | 1 | rp-19 |

## Gold metrics

- answer_accuracy: 0.936
- answer_fact_recall: 0.952
- candidate_fact_coverage: 0.849
- rerank_fact_coverage: 0.936
- context_recall: 0.936
- citation_precision: 0.777
- false_abstention_rate: 0.000
- hallucinated_answer_rate: 0.077
- correct_abstention_rate: 0.923

## LLM-judge scores (an opinion, not gold)

- judge_faithfulness: 0.989
- judge_answer_relevance: 0.992
- judge_context_precision: 0.497
- judge_context_recall: 0.992
- judge >= 0.9 faithful but wrong by gold labels: 3 answer(s)

Citation flags: none. Evaluator failures: 0.

# Comparison: final-default-r3 vs final-default-r2

Verdict: **latency_changed**. 76 paired questions; comparable: True.

## Gold metrics (95% CI at family-corrected alpha 0.00071 per metric)

| Metric | Stage | Baseline | Current | Delta | CI | Verdict |
|---|---|---|---|---|---|---|
| cand_fact_coverage | hybrid_fusion | 0.841 | 0.849 | +0.008 | [+0.000, +0.048] | no significant change |
| cand_recall | hybrid_fusion | 0.835 | 0.843 | +0.008 | [+0.000, +0.048] | no significant change |
| cand_hit_rate | hybrid_fusion | 0.905 | 0.905 | +0.000 | [+0.000, +0.000] | no significant change |
| cand_mrr | hybrid_fusion | 0.741 | 0.740 | -0.001 | [-0.008, +0.000] | no significant change |
| cand_ndcg | hybrid_fusion | 0.747 | 0.752 | +0.005 | [-0.003, +0.035] | no significant change |
| rerank_fact_coverage | reranking | 0.929 | 0.936 | +0.008 | [+0.000, +0.048] | no significant change |
| rerank_recall | reranking | 0.922 | 0.930 | +0.008 | [+0.000, +0.048] | no significant change |
| rerank_mrr | reranking | 0.918 | 0.918 | +0.000 | [-0.040, +0.040] | no significant change |
| rerank_ndcg | reranking | 0.898 | 0.904 | +0.007 | [-0.017, +0.037] | no significant change |
| context_recall | context_construction | 0.929 | 0.936 | +0.008 | [+0.000, +0.048] | no significant change |
| answer_fact_recall | generation | 0.944 | 0.952 | +0.008 | [+0.000, +0.048] | no significant change |
| answer_correct | generation | 0.921 | 0.936 | +0.016 | [+0.000, +0.095] | no significant change |
| citation_precision | citation_validation | 0.759 | 0.777 | +0.017 | [-0.029, +0.087] | no significant change |
| citation_recall | citation_validation | 0.921 | 0.929 | +0.008 | [+0.000, +0.048] | no significant change |

## LLM-judge scores (reported, never used to call a regression)

| Metric | Delta | CI |
|---|---|---|
| judge_faithfulness | -0.009 | [-0.032, +0.004] |
| judge_answer_relevance | -0.004 | [-0.024, +0.012] |
| judge_context_precision | -0.006 | [-0.027, +0.016] |
| judge_context_recall | +0.000 | [-0.024, +0.024] |

## Latency (per-question stage timings)

| Key | Stage | Baseline p95 ms | Current p95 ms | Ratio | Verdict |
|---|---|---|---|---|---|
| evidence_manifest_ms | context_construction | 16 | 19 | 1.183 | ok |
| retrieval_vector_search_ms | dense_retrieval | 28 | 28 | 1.008 | ok |
| retrieval_query_embedding_ms | embedding | 241 | 527 | 2.186 | regression |
| evaluation_ms | evaluation | 3540 | 5176 | 1.462 | ok |
| retrieval_exact_search_ms | exact_retrieval | 25 | 29 | 1.15 | ok |
| generation_ms | generation | 22814 | 20517 | 0.899 | ok |
| retrieval_fusion_ms | hybrid_fusion | 1 | 1 | 1.156 | ok |
| guardrail_output_ms | output_guard | 17 | 18 | 1.078 | ok |
| spellcheck_ms | query_rewriting | 2322 | 3061 | 1.318 | ok |
| rerank_ms | reranking | 6294 | 7731 | 1.228 | ok |
| retrieval_ms | retrieval | 1913 | 4081 | 2.134 | ok |
| retrieval_bm25_search_ms | sparse_retrieval | 73 | 95 | 1.308 | ok |

1 latency regression(s) flagged.
