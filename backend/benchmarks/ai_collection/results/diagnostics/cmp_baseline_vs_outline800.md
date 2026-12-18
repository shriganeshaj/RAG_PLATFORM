# Paired comparison: baseline -> outline800

63 answerable questions in common. Delta = after - before. **bold** = credible (bootstrap 95% CI excludes 0 and sign-test p<0.05).

## By stage (all answerable questions)

| stage | metric | before | after | paired delta [95% CI] | wins/losses/ties | sign p |
|---|---|---|---|---|---|---|
| dense | hit@5 | 0.7302 | 0.8571 | **+0.127 [+0.032, +0.222]** | 9/1/53 | 0.0215 |
| dense | hit@10 | 0.8095 | 0.9048 | **+0.095 [+0.032, +0.175]** | 6/0/57 | 0.0312 |
| dense | hit@20 | 0.9206 | 0.9524 | +0.032 [+0.000, +0.079] | 2/0/61 | 0.5 |
| dense | MRR@10 | 0.5527 | 0.7132 | **+0.161 [+0.088, +0.240]** | 21/2/40 | 0.0001 |
| sparse | hit@5 | 0.9048 | 0.9365 | +0.032 [+0.000, +0.079] | 2/0/61 | 0.5 |
| sparse | hit@10 | 0.9365 | 0.9365 | +0.000 [+0.000, +0.000] | 0/0/63 | 1.0 |
| sparse | hit@20 | 0.9365 | 0.9365 | +0.000 [+0.000, +0.000] | 0/0/63 | 1.0 |
| sparse | MRR@10 | 0.7734 | 0.8201 | **+0.047 [+0.005, +0.095]** | 8/1/54 | 0.0391 |
| rrf | hit@5 | 0.8571 | 0.9048 | +0.048 [-0.016, +0.111] | 4/1/58 | 0.375 |
| rrf | hit@10 | 0.9365 | 0.9365 | +0.000 [+0.000, +0.000] | 0/0/63 | 1.0 |
| rrf | hit@20 | 0.9524 | 0.9524 | +0.000 [+0.000, +0.000] | 0/0/63 | 1.0 |
| rrf | MRR@10 | 0.6963 | 0.7587 | +0.062 [-0.002, +0.127] | 15/6/42 | 0.0784 |
| pool | hit@5 | 0.8571 | 0.9048 | +0.048 [-0.016, +0.111] | 4/1/58 | 0.375 |
| pool | hit@10 | 0.9048 | 0.9206 | +0.016 [-0.032, +0.064] | 2/1/60 | 1.0 |
| pool | hit@20 | 0.9524 | 0.9524 | +0.000 [+0.000, +0.000] | 0/0/63 | 1.0 |
| pool | MRR@10 | 0.6911 | 0.7515 | +0.060 [-0.000, +0.122] | 15/6/42 | 0.0784 |
| pool | gold-fact coverage@5 | 0.7857 | 0.8333 | +0.048 [-0.016, +0.111] | 5/1/57 | 0.2188 |
| pool | gold-fact coverage@10 | 0.8333 | 0.8730 | +0.040 [-0.008, +0.087] | 4/1/58 | 0.375 |

## Pool by subset (hit@5 / MRR@10 / fact coverage@5)

| subset | n | before | after |
|---|---|---|---|
| all answerable | 63 | 0.857 / 0.691 / 0.786 | 0.905 / 0.751 / 0.833 |
| cross_doc / multi_hop / comparison | 15 | 1.000 / 0.652 / 0.733 | 1.000 / 0.694 / 0.733 |
| technical identifier (exact_number) | 13 | 0.923 / 0.814 / 0.923 | 1.000 / 0.872 / 1.000 |
| table | 4 | 0.750 / 0.625 / 0.750 | 0.750 / 0.750 / 0.750 |
| factual / definition / procedural | 31 | 0.774 / 0.667 / 0.758 | 0.839 / 0.729 / 0.823 |

## Questions whose pool hit@5 changed (4 fixed, 1 regressed)

- **FIXED** `ab-07` (factual): best gold rank in pool 6 -> 1
- **FIXED** `cs-04` (exact_number): best gold rank in pool 13 -> 3
- **FIXED** `cs-09` (definition): best gold rank in pool 11 -> 2
- **FIXED** `rp-13` (factual): best gold rank in pool 7 -> 5
- **REGRESSED** `cs-08` (definition): best gold rank in pool 1 -> 7

## Large rank movements (|ΔRR|>0.2): 11 up, 3 down

- down `cs-08` (definition): best gold rank 1 -> 7
- down `rp-04` (exact_number): best gold rank 1 -> 2
- down `rp-09` (factual): best gold rank 1 -> 2
