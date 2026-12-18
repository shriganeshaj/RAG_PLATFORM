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

# Comparison: final-default-r3 vs ai-default

Verdict: **no_regression_detected**. 76 paired questions; comparable: True.

## Gold metrics (95% CI at family-corrected alpha 0.00071 per metric)

| Metric | Stage | Baseline | Current | Delta | CI | Verdict |
|---|---|---|---|---|---|---|
| cand_fact_coverage | hybrid_fusion | 0.786 | 0.849 | +0.064 | [-0.048, +0.191] | no significant change |
| cand_recall | hybrid_fusion | 0.779 | 0.843 | +0.064 | [-0.048, +0.191] | no significant change |
| cand_hit_rate | hybrid_fusion | 0.857 | 0.905 | +0.048 | [-0.064, +0.175] | no significant change |
| cand_mrr | hybrid_fusion | 0.676 | 0.740 | +0.064 | [-0.064, +0.190] | no significant change |
| cand_ndcg | hybrid_fusion | 0.684 | 0.752 | +0.068 | [-0.045, +0.181] | no significant change |
| rerank_fact_coverage | reranking | 0.825 | 0.936 | +0.111 | [+0.024, +0.238] | improvement |
| rerank_recall | reranking | 0.816 | 0.930 | +0.114 | [+0.024, +0.235] | improvement |
| rerank_mrr | reranking | 0.735 | 0.918 | +0.183 | [+0.049, +0.339] | improvement |
| rerank_ndcg | reranking | 0.737 | 0.904 | +0.168 | [+0.059, +0.299] | improvement |
| context_recall | context_construction | 0.714 | 0.936 | +0.222 | [+0.079, +0.389] | improvement |
| answer_fact_recall | generation | 0.746 | 0.952 | +0.206 | [+0.056, +0.389] | improvement |
| answer_correct | generation | 0.714 | 0.936 | +0.222 | [+0.032, +0.429] | improvement |
| citation_precision | citation_validation | 0.757 | 0.815 | +0.057 | [-0.070, +0.199] | no significant change |
| citation_recall | citation_validation | 0.675 | 0.929 | +0.254 | [+0.103, +0.429] | improvement |

## LLM-judge scores (reported, never used to call a regression)

| Metric | Delta | CI |
|---|---|---|
| judge_faithfulness | +0.028 | [-0.005, +0.066] |
| judge_answer_relevance | +0.032 | [-0.010, +0.086] |
| judge_context_precision | +0.176 | [+0.102, +0.253] |
| judge_context_recall | +0.090 | [+0.025, +0.172] |

## Latency (per-question stage timings)

| Key | Stage | Baseline p95 ms | Current p95 ms | Ratio | Verdict |
|---|---|---|---|---|---|
| evidence_manifest_ms | context_construction | 28 | 19 | 0.665 | ok |
| retrieval_vector_search_ms | dense_retrieval | 50 | 28 | 0.568 | ok |
| retrieval_query_embedding_ms | embedding | 2075 | 527 | 0.254 | ok |
| evaluation_ms | evaluation | 19475 | 5176 | 0.266 | ok |
| retrieval_exact_search_ms | exact_retrieval | 28 | 29 | 1.034 | ok |
| generation_ms | generation | 24853 | 20517 | 0.826 | ok |
| retrieval_fusion_ms | hybrid_fusion | 0 | 1 | 1.51 | ok |
| guardrail_output_ms | output_guard | 30 | 18 | 0.595 | ok |
| spellcheck_ms | query_rewriting | 3999 | 3061 | 0.765 | ok |
| rerank_ms | reranking | 15005 | 7731 | 0.515 | ok |
| retrieval_ms | retrieval | 3599 | 4081 | 1.134 | ok |
| retrieval_bm25_search_ms | sparse_retrieval | 63 | 95 | 1.507 | ok |

0 latency regression(s) flagged.
