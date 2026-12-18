# Paired comparison: baseline -> final_v2

63 answerable questions in common. Delta = after - before. **bold** = credible (bootstrap 95% CI excludes 0 and sign-test p<0.05).

## By stage (all answerable questions)

| stage | metric | before | after | paired delta [95% CI] | wins/losses/ties | sign p |
|---|---|---|---|---|---|---|
| dense | hit@5 | 0.7302 | 0.8095 | +0.079 [-0.032, +0.191] | 9/4/50 | 0.2668 |
| dense | hit@10 | 0.8095 | 0.9048 | +0.095 [+0.016, +0.191] | 7/1/55 | 0.0703 |
| dense | hit@20 | 0.9206 | 0.9683 | +0.048 [+0.000, +0.111] | 3/0/60 | 0.25 |
| dense | MRR@10 | 0.5527 | 0.6736 | **+0.121 [+0.032, +0.212]** | 22/9/32 | 0.0294 |
| sparse | hit@5 | 0.9048 | 0.9365 | +0.032 [+0.000, +0.079] | 2/0/61 | 0.5 |
| sparse | hit@10 | 0.9365 | 0.9365 | +0.000 [+0.000, +0.000] | 0/0/63 | 1.0 |
| sparse | hit@20 | 0.9365 | 0.9365 | +0.000 [+0.000, +0.000] | 0/0/63 | 1.0 |
| sparse | MRR@10 | 0.7734 | 0.8333 | +0.060 [+0.011, +0.118] | 9/2/52 | 0.0654 |
| rrf | hit@5 | 0.8571 | 0.9048 | +0.048 [-0.016, +0.111] | 4/1/58 | 0.375 |
| rrf | hit@10 | 0.9365 | 0.9365 | +0.000 [-0.048, +0.048] | 1/1/61 | 1.0 |
| rrf | hit@20 | 0.9524 | 0.9683 | +0.016 [+0.000, +0.048] | 1/0/62 | 1.0 |
| rrf | MRR@10 | 0.6963 | 0.7506 | +0.054 [-0.011, +0.120] | 15/8/40 | 0.21 |
| pool | hit@5 | 0.8571 | 0.9048 | +0.048 [-0.016, +0.111] | 4/1/58 | 0.375 |
| pool | hit@10 | 0.9048 | 0.9206 | +0.016 [-0.048, +0.079] | 3/2/58 | 1.0 |
| pool | hit@20 | 0.9524 | 0.9683 | +0.016 [+0.000, +0.048] | 1/0/62 | 1.0 |
| pool | MRR@10 | 0.6911 | 0.7422 | +0.051 [-0.013, +0.116] | 14/8/41 | 0.2863 |
| pool | gold-fact coverage@5 | 0.7857 | 0.8492 | +0.064 [+0.000, +0.135] | 6/1/56 | 0.125 |
| pool | gold-fact coverage@10 | 0.8333 | 0.8889 | +0.056 [+0.000, +0.119] | 6/2/55 | 0.2891 |

## Pool by subset (hit@5 / MRR@10 / fact coverage@5)

| subset | n | before | after |
|---|---|---|---|
| all answerable | 63 | 0.857 / 0.691 / 0.786 | 0.905 / 0.742 / 0.849 |
| cross_doc / multi_hop / comparison | 15 | 1.000 / 0.652 / 0.733 | 1.000 / 0.656 / 0.767 |
| technical identifier (exact_number) | 13 | 0.923 / 0.814 / 0.923 | 1.000 / 0.910 / 1.000 |
| table | 4 | 0.750 / 0.625 / 0.750 | 0.750 / 0.750 / 0.750 |
| factual / definition / procedural | 31 | 0.774 / 0.667 / 0.758 | 0.839 / 0.713 / 0.839 |

## Questions whose pool hit@5 changed (4 fixed, 1 regressed)

- **FIXED** `ab-07` (factual): best gold rank in pool 6 -> 1
- **FIXED** `cs-04` (exact_number): best gold rank in pool 13 -> 3
- **FIXED** `cs-09` (definition): best gold rank in pool 11 -> 2
- **FIXED** `cs-13` (procedural): best gold rank in pool 12 -> 5
- **REGRESSED** `cs-08` (definition): best gold rank in pool 1 -> 7

## Large rank movements (|ΔRR|>0.2): 11 up, 4 down

- down `cs-08` (definition): best gold rank 1 -> 7
- down `rp-08` (procedural): best gold rank 1 -> 2
- down `rp-09` (factual): best gold rank 1 -> 2
- down `rp-16` (cross_doc): best gold rank 1 -> 2
