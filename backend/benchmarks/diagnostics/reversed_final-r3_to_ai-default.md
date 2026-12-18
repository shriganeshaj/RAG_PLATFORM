# Diagnosis: ai-default

76 questions (63 answerable, 13 unanswerable; 63 with gold evidence indexed, 0 without).

## Gold evidence funnel

| Stage | Gold fact coverage | Change vs previous |
|---|---|---|
| candidates | 0.786 | — |
| reranking | 0.825 | 0.040 |
| context | 0.714 | -0.111 |
| answer | 0.746 | 0.032 |

## Failure classes (gold labels only)

| First stage that explains it | Class | Questions | Examples |
|---|---|---|---|
| generation | answered_unanswerable | 10 | ab-17, ab-18, cs-16, cs-17, cs-18 |
| generation | incorrect_abstention | 9 | ab-05, ab-08, ab-15, cs-10, cs-11 |
| hybrid_fusion | retrieval_miss | 9 | ab-07, cs-15, ml-12, ml-13, ml-16 |

## Gold metrics

- answer_accuracy: 0.714
- answer_fact_recall: 0.746
- candidate_fact_coverage: 0.786
- rerank_fact_coverage: 0.825
- context_recall: 0.714
- citation_precision: 0.757
- false_abstention_rate: 0.143
- hallucinated_answer_rate: 0.769
- correct_abstention_rate: 0.231

## LLM-judge scores (an opinion, not gold)

- judge_faithfulness: 0.960
- judge_answer_relevance: 0.960
- judge_context_precision: 0.325
- judge_context_recall: 0.902
- judge >= 0.9 faithful but wrong by gold labels: 6 answer(s)

Citation flags: {'missing_citation': 4}. Evaluator failures: 8.

# Comparison: ai-default vs final-default-r3

Verdict: **regression**. 76 paired questions; comparable: True.

## Gold metrics (95% CI at family-corrected alpha 0.00071 per metric)

| Metric | Stage | Baseline | Current | Delta | CI | Verdict |
|---|---|---|---|---|---|---|
| cand_fact_coverage | hybrid_fusion | 0.849 | 0.786 | -0.064 | [-0.191, +0.048] | no significant change |
| cand_recall | hybrid_fusion | 0.843 | 0.779 | -0.064 | [-0.191, +0.048] | no significant change |
| cand_hit_rate | hybrid_fusion | 0.905 | 0.857 | -0.048 | [-0.175, +0.064] | no significant change |
| cand_mrr | hybrid_fusion | 0.740 | 0.676 | -0.064 | [-0.190, +0.064] | no significant change |
| cand_ndcg | hybrid_fusion | 0.752 | 0.684 | -0.068 | [-0.181, +0.045] | no significant change |
| rerank_fact_coverage | reranking | 0.936 | 0.825 | -0.111 | [-0.238, -0.024] | regression |
| rerank_recall | reranking | 0.930 | 0.816 | -0.114 | [-0.235, -0.024] | regression |
| rerank_mrr | reranking | 0.918 | 0.735 | -0.183 | [-0.339, -0.049] | regression |
| rerank_ndcg | reranking | 0.904 | 0.737 | -0.168 | [-0.299, -0.059] | regression |
| context_recall | context_construction | 0.936 | 0.714 | -0.222 | [-0.389, -0.079] | regression |
| answer_fact_recall | generation | 0.952 | 0.746 | -0.206 | [-0.389, -0.056] | regression |
| answer_correct | generation | 0.936 | 0.714 | -0.222 | [-0.429, -0.032] | regression |
| citation_precision | citation_validation | 0.815 | 0.757 | -0.057 | [-0.199, +0.070] | no significant change |
| citation_recall | citation_validation | 0.929 | 0.675 | -0.254 | [-0.429, -0.103] | regression |

## LLM-judge scores (reported, never used to call a regression)

| Metric | Delta | CI |
|---|---|---|
| judge_faithfulness | -0.028 | [-0.066, +0.005] |
| judge_answer_relevance | -0.032 | [-0.086, +0.010] |
| judge_context_precision | -0.176 | [-0.253, -0.102] |
| judge_context_recall | -0.090 | [-0.172, -0.025] |

## Latency (per-question stage timings)

| Key | Stage | Baseline p95 ms | Current p95 ms | Ratio | Verdict |
|---|---|---|---|---|---|
| evidence_manifest_ms | context_construction | 19 | 28 | 1.503 | ok |
| retrieval_vector_search_ms | dense_retrieval | 28 | 50 | 1.76 | ok |
| retrieval_query_embedding_ms | embedding | 527 | 2075 | 3.94 | regression |
| evaluation_ms | evaluation | 5176 | 19475 | 3.763 | regression |
| retrieval_exact_search_ms | exact_retrieval | 29 | 28 | 0.967 | ok |
| generation_ms | generation | 20517 | 24853 | 1.211 | ok |
| retrieval_fusion_ms | hybrid_fusion | 1 | 0 | 0.662 | ok |
| guardrail_output_ms | output_guard | 18 | 30 | 1.679 | ok |
| spellcheck_ms | query_rewriting | 3061 | 3999 | 1.306 | ok |
| rerank_ms | reranking | 7731 | 15005 | 1.941 | regression |
| retrieval_ms | retrieval | 4081 | 3599 | 0.882 | ok |
| retrieval_bm25_search_ms | sparse_retrieval | 95 | 63 | 0.664 | ok |

3 latency regression(s) flagged.
