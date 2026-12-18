"""Paired before/after report over end-to-end benchmark runs.

Reads the JSON reports written by `run_collection_benchmark.py` (same 76 questions in every run) and
produces, for a BEFORE run and an AFTER run:

  * overall metrics, string-match and (with --adjudications) manually adjudicated side by side
  * paired per-question deltas with bootstrap 95% CI and exact sign test
  * the four groups the task names: cross-document, technical identifier, table/numerical, unanswerable
  * latency P50/P95 per stage
  * the per-question matrix: which questions were fixed, which regressed

Adjudications are a separate, human-written file (benchmarks/ai_collection/adjudications.json); the
gold labels are never edited and the string-match numbers are always shown.

    python scripts/report_runs.py --before results/ai-default.json --after results/final-default-r3.json \
        --adjudications adjudications.json --out results/report_before_after.md
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

import retrieval_diag_lib as L  # noqa: E402

GROUPS = {
    "cross-document (cross_doc, multi_hop, comparison)": {"cross_doc", "multi_hop", "comparison"},
    "technical identifier (exact_number)": {"exact_number"},
    "table / numerical (table)": {"table"},
    "factual / definition / procedural": {"factual", "definition", "procedural"},
}
METRICS = [
    ("answer correct (string match)", "answer_correct", True),
    ("answer fact recall", "answer_fact_recall", True),
    ("retrieval: gold in candidates (fact coverage)", "cand_fact_coverage", True),
    ("retrieval: MRR (candidates)", "cand_mrr", True),
    ("retrieval: nDCG (candidates)", "cand_ndcg", True),
    ("post-rerank fact coverage@K", "rerank_fact_coverage", True),
    ("final-context recall", "context_recall", True),
    ("final-context precision", "context_precision", True),
    ("citation precision", "citation_precision", True),
    ("citation recall", "citation_recall", True),
    ("judge faithfulness", "judge_faithfulness", True),
]


def _load(path: Path) -> dict[str, dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = {r["id"]: r for r in data["rows"]}
    bad = [i for i, r in rows.items() if r.get("error")]
    if bad:
        raise SystemExit(f"{path.name}: {len(bad)} rows errored ({bad[:5]}...) - this run is not comparable")
    return rows


def _num(v) -> float | None:
    if v is None:
        return None
    return float(v)


def _adjudicated_correct(rows: dict, adj: dict) -> dict[str, float]:
    out = {}
    for i, r in rows.items():
        if not r.get("answerable", True):
            continue
        ok = bool(r.get("answer_correct"))
        verdict = (adj.get(i) or {}).get("adjudicated", "")
        if verdict.startswith("correct"):
            ok = True
        out[i] = float(ok)
    return out


def _fmt(d: dict) -> str:
    t = f"{d['mean_delta']:+.3f} [{d['ci95'][0]:+.3f}, {d['ci95'][1]:+.3f}]"
    return f"**{t}**" if d["credible"] else t


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.mean(xs) if xs else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--before", type=Path, required=True)
    ap.add_argument("--after", type=Path, required=True)
    ap.add_argument("--adjudications", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--before-name", default="before")
    ap.add_argument("--after-name", default="after")
    ap.add_argument("--adjudicated-run", default=None, help="only adjudications recorded for this run label apply")
    args = ap.parse_args()

    a, b = _load(args.before), _load(args.after)
    ids = sorted(set(a) & set(b))
    ans = [i for i in ids if a[i].get("answerable", True)]
    unans = [i for i in ids if not a[i].get("answerable", True)]
    adj = {}
    if args.adjudications:
        adj = {x["id"]: x for x in json.loads(args.adjudications.read_text(encoding="utf-8"))["adjudications"]
               if args.adjudicated_run is None or x.get("run") in (None, args.adjudicated_run)}
    A, B = args.before_name, args.after_name

    md = [f"# Before / after: {A} -> {B}", "",
          f"{len(ids)} questions ({len(ans)} answerable, {len(unans)} unanswerable). Paired by question; "
          "**bold** = credible (bootstrap 95% CI excludes 0 and exact sign test p<0.05).", ""]

    # -- headline ------------------------------------------------------------------------
    md += ["## Headline", "", f"| metric | {A} | {B} | paired delta [95% CI] | W/L/T | sign p |", "|---|---|---|---|---|---|"]
    for name, key, _ in METRICS:
        xa = [_num(a[i].get(key)) for i in ans]
        xb = [_num(b[i].get(key)) for i in ans]
        pairs = [(p, q) for p, q in zip(xa, xb) if p is not None and q is not None]
        if not pairs:
            continue
        d = L.paired_delta([p for p, _ in pairs], [q for _, q in pairs])
        md.append(f"| {name} | {_mean([p for p, _ in pairs]):.3f} | {_mean([q for _, q in pairs]):.3f} | {_fmt(d)} | "
                  f"{d['wins']}/{d['losses']}/{d['ties']} | {d['sign_test_p']} |")
    if adj:
        # adjudications were made on the AFTER run's answers only, so only that column is adjudicated
        cb = _adjudicated_correct(b, adj)
        base = _mean(_num(a[i].get("answer_correct")) for i in ans)
        md.append(f"| answer correct, {B} ADJUDICATED (baseline stays string-match) | {base:.3f} | {_mean(cb.values()):.3f} | "
                  f"{_mean(cb.values()) - base:+.3f} | | |")

    # -- abstention ----------------------------------------------------------------------
    def halluc(rows, i):
        return not rows[i].get("abstained")

    def adjud_halluc(rows, i):
        v = (adj.get(i) or {}).get("adjudicated", "")
        return halluc(rows, i) and not v.startswith("acceptable")

    md += ["", "## Abstention behaviour", "", f"| | {A} | {B} |", "|---|---|---|",
           f"| unanswerable answered (string match) | {sum(halluc(a, i) for i in unans)}/{len(unans)} | {sum(halluc(b, i) for i in unans)}/{len(unans)} |"]
    if adj:
        md.append(f"| unanswerable answered, {B} adjudicated | (not adjudicated) | {sum(adjud_halluc(b, i) for i in unans)}/{len(unans)} |")
    md.append(f"| false refusals of answerable | {sum(bool(a[i].get('false_abstention')) for i in ans)}/{len(ans)} | {sum(bool(b[i].get('false_abstention')) for i in ans)}/{len(ans)} |")
    md.append(f"| must-not-claim violations | {sum(len(a[i].get('must_not_claim_violations') or []) for i in ids)} | {sum(len(b[i].get('must_not_claim_violations') or []) for i in ids)} |")
    md.append(f"| judge failures (evaluation_status != ok) | {sum(1 for i in ids if a[i].get('judge_status') not in (None, 'ok'))} | {sum(1 for i in ids if b[i].get('judge_status') not in (None, 'ok'))} |")

    # -- groups --------------------------------------------------------------------------
    md += ["", "## By question group", "",
           f"| group | n | answer correct {A} -> {B} | candidate fact coverage | final-context recall | citation recall |", "|---|---|---|---|---|---|"]
    for gname, cats in GROUPS.items():
        sel = [i for i in ans if a[i]["category"] in cats]
        if not sel:
            continue
        f = lambda rows, k: _mean(_num(rows[i].get(k)) for i in sel)  # noqa: E731
        md.append(f"| {gname} | {len(sel)} | {f(a, 'answer_correct'):.2f} -> {f(b, 'answer_correct'):.2f} | "
                  f"{f(a, 'cand_fact_coverage'):.2f} -> {f(b, 'cand_fact_coverage'):.2f} | "
                  f"{f(a, 'context_recall'):.2f} -> {f(b, 'context_recall'):.2f} | {f(a, 'citation_recall'):.2f} -> {f(b, 'citation_recall'):.2f} |")
    md.append(f"| unanswerable | {len(unans)} | correct abstention {sum(bool(a[i].get('abstained')) for i in unans)}/{len(unans)} -> "
              f"{sum(bool(b[i].get('abstained')) for i in unans)}/{len(unans)} | | | |")

    # -- latency -------------------------------------------------------------------------
    def pct(rows, key, p):
        xs = sorted(_num(r.get("latency_ms", {}).get(key)) for r in rows.values() if r.get("latency_ms", {}).get(key) is not None)
        return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))] if xs else float("nan")

    wa, wb = sorted(r["wall_ms"] for r in a.values()), sorted(r["wall_ms"] for r in b.values())
    q = lambda xs, p: xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))]  # noqa: E731
    md += ["", "## Latency (ms, P50 / P95)", "", f"| stage | {A} | {B} |", "|---|---|---|",
           f"| end-to-end (wall) | {q(wa, .5):.0f} / {q(wa, .95):.0f} | {q(wb, .5):.0f} / {q(wb, .95):.0f} |"]
    for st in ("retrieval_ms", "rerank_ms", "evidence_manifest_ms", "generation_ms", "evaluation_ms"):
        md.append(f"| {st[:-3]} | {pct(a, st, .5):.0f} / {pct(a, st, .95):.0f} | {pct(b, st, .5):.0f} / {pct(b, st, .95):.0f} |")

    # -- per question --------------------------------------------------------------------
    def state(r):
        if not r.get("answerable", True):
            return "abstained" if r.get("abstained") else "ANSWERED"
        if r.get("abstained"):
            return "REFUSED"
        return "correct" if r.get("answer_correct") else "wrong"

    md += ["", "## Per question", "", f"| id | category | {A} | {B} | change | adjudication |", "|---|---|---|---|---|---|"]
    rank = {"REFUSED": 0, "wrong": 1, "ANSWERED": 0, "abstained": 2, "correct": 2}
    for i in ids:
        sa, sb = state(a[i]), state(b[i])
        change = "" if sa == sb else ("FIXED" if rank[sb] > rank[sa] else "REGRESSED")
        note = (adj.get(i) or {}).get("adjudicated", "") if adj.get(i, {}).get("run", True) else ""
        md.append(f"| {i} | {a[i]['category']} | {sa} | {sb} | {change} | {note} |")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
