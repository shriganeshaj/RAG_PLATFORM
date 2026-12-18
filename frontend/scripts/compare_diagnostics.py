"""Paired before/after comparison of two `diagnose_retrieval.py` outputs.

Both runs must be over the same questions. Per question it takes the rank of the best gold chunk
at each stage and derives hit@K, reciprocal rank and gold-fact coverage; then it reports the
paired mean difference with a bootstrap 95% CI and an exact sign test, plus the list of
questions that were FIXED and the ones that REGRESSED (a before/after claim with no list of
regressions is not a claim anyone can check).

    python scripts/compare_diagnostics.py before.json after.json --out cmp.md
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

import retrieval_diag_lib as L  # noqa: E402

STAGES = ("dense", "sparse", "rrf", "pool")
SUBSETS = {
    "all answerable": None,
    "cross_doc / multi_hop / comparison": {"cross_doc", "multi_hop", "comparison"},
    "technical identifier (exact_number)": {"exact_number"},
    "table": {"table"},
    "factual / definition / procedural": {"factual", "definition", "procedural"},
}


def _per_question(path: Path) -> tuple[dict, dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for r in data["records"]:
        if not r["item"].get("answerable", True) or "stages" not in r:
            continue
        st = r["stages"]
        row = {"category": r["item"]["category"]}
        for s in STAGES:
            rank = st["stage_hits"][s]["best_rank"]
            row[f"{s}_rank"] = rank
            for k in (5, 10, 20):
                row[f"{s}_hit@{k}"] = float(rank is not None and rank <= k)
            row[f"{s}_rr@10"] = 1.0 / rank if rank and rank <= 10 else 0.0
        facts = st["facts"]
        for k in (5, 10):
            row[f"pool_factcov@{k}"] = sum(1 for f in facts if f["pool_rank"] and f["pool_rank"] <= k) / max(1, len(facts))
        out[r["item"]["id"]] = row
    return out, data


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("before", type=Path)
    ap.add_argument("after", type=Path)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    a, da = _per_question(args.before)
    b, db = _per_question(args.after)
    ids = sorted(set(a) & set(b))
    md = [f"# Paired comparison: {da['label']} -> {db['label']}", "",
          f"{len(ids)} answerable questions in common. Delta = after - before. "
          "**bold** = credible (bootstrap 95% CI excludes 0 and sign-test p<0.05).", ""]

    def fmt(d):
        t = f"{d['mean_delta']:+.3f} [{d['ci95'][0]:+.3f}, {d['ci95'][1]:+.3f}]"
        return f"**{t}**" if d["credible"] else t

    metrics = [("hit@5", "{s}_hit@5"), ("hit@10", "{s}_hit@10"), ("hit@20", "{s}_hit@20"), ("MRR@10", "{s}_rr@10")]
    md += ["## By stage (all answerable questions)", "",
           "| stage | metric | before | after | paired delta [95% CI] | wins/losses/ties | sign p |", "|---|---|---|---|---|---|---|"]
    summary = {}
    for s in STAGES:
        for label, key in metrics:
            k = key.format(s=s)
            xa, xb = [a[i][k] for i in ids], [b[i][k] for i in ids]
            d = L.paired_delta(xa, xb)
            summary[f"{s}.{label}"] = d
            md.append(f"| {s} | {label} | {sum(xa) / len(xa):.4f} | {sum(xb) / len(xb):.4f} | {fmt(d)} | "
                      f"{d['wins']}/{d['losses']}/{d['ties']} | {d['sign_test_p']} |")
    for k in ("pool_factcov@5", "pool_factcov@10"):
        xa, xb = [a[i][k] for i in ids], [b[i][k] for i in ids]
        d = L.paired_delta(xa, xb)
        summary[k] = d
        md.append(f"| pool | gold-fact coverage@{k.split('@')[1]} | {sum(xa) / len(xa):.4f} | {sum(xb) / len(xb):.4f} | {fmt(d)} | "
                  f"{d['wins']}/{d['losses']}/{d['ties']} | {d['sign_test_p']} |")

    md += ["", "## Pool by subset (hit@5 / MRR@10 / fact coverage@5)", "",
           "| subset | n | before | after |", "|---|---|---|---|"]
    for name, cats in SUBSETS.items():
        sel = [i for i in ids if cats is None or a[i]["category"] in cats]
        if not sel:
            continue
        m = lambda rows, k: sum(rows[i][k] for i in sel) / len(sel)  # noqa: E731
        md.append(f"| {name} | {len(sel)} | {m(a, 'pool_hit@5'):.3f} / {m(a, 'pool_rr@10'):.3f} / {m(a, 'pool_factcov@5'):.3f} "
                  f"| {m(b, 'pool_hit@5'):.3f} / {m(b, 'pool_rr@10'):.3f} / {m(b, 'pool_factcov@5'):.3f} |")

    fixed = [i for i in ids if a[i]["pool_hit@5"] < b[i]["pool_hit@5"]]
    regressed = [i for i in ids if a[i]["pool_hit@5"] > b[i]["pool_hit@5"]]
    md += ["", f"## Questions whose pool hit@5 changed ({len(fixed)} fixed, {len(regressed)} regressed)", ""]
    for tag, group in (("FIXED", fixed), ("REGRESSED", regressed)):
        for i in group:
            md.append(f"- **{tag}** `{i}` ({a[i]['category']}): best gold rank in pool {a[i]['pool_rank']} -> {b[i]['pool_rank']}")
    rr_up = [i for i in ids if b[i]["pool_rr@10"] - a[i]["pool_rr@10"] > 0.2]
    rr_dn = [i for i in ids if a[i]["pool_rr@10"] - b[i]["pool_rr@10"] > 0.2]
    md += ["", f"## Large rank movements (|ΔRR|>0.2): {len(rr_up)} up, {len(rr_dn)} down", ""]
    for i in rr_dn:
        md.append(f"- down `{i}` ({a[i]['category']}): best gold rank {a[i]['pool_rank']} -> {b[i]['pool_rank']}")
    text = "\n".join(md) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        args.out.with_suffix(".json").write_text(json.dumps({"summary": summary, "fixed": fixed, "regressed": regressed}, indent=1), encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
