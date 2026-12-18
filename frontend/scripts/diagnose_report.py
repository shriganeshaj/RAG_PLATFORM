"""Stage-attributed diagnosis and comparison of benchmark reports, from the command line.

Reads reports written by the existing harness (`run_collection_benchmark.py` / `run_quality_eval.py`) and applies
the same deterministic checks the admin API serves (app/diagnostics/quality.py): gold-label failure classes per
stage, the gold evidence funnel, the LLM-judge scores kept in their own section, and a paired comparison between
two runs with bootstrap confidence intervals and a family-wise false-positive correction.

    python scripts/diagnose_report.py benchmarks/ai_collection/results/final-default-r3.json
    python scripts/diagnose_report.py CURRENT.json --baseline BASELINE.json --out benchmarks/diagnostics/cmp

Nothing is re-run and no model is called. Exit code is 1 when the comparison finds a regression.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app.diagnostics import quality  # noqa: E402


def _load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data.get("rows"), list):
        raise SystemExit(f"{path} is not a benchmark report (no per-question rows)")
    return data


def _fmt(v) -> str:
    return "—" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))


def render_diagnosis(label: str, d: dict) -> str:
    out = [f"# Diagnosis: {label}", "",
           f"{d['questions']} questions ({d['answerable']} answerable, {d['unanswerable']} unanswerable; "
           f"{d['labelled_answerable']} with gold evidence indexed, {d['gold_problems']} without).", "",
           "## Gold evidence funnel", "", "| Stage | Gold fact coverage | Change vs previous |", "|---|---|---|"]
    for f in d["funnel"]:
        out.append(f"| {f['stage']} | {_fmt(f['value'])} | {_fmt(f['change_vs_previous'])} |")
    out += ["", "## Failure classes (gold labels only)", ""]
    if d["failure_classes"]:
        out += ["| First stage that explains it | Class | Questions | Examples |", "|---|---|---|---|"]
        for name, f in d["failure_classes"].items():
            ex = ", ".join(e["id"] for e in f["examples"])
            out.append(f"| {f['stage'] or '—'} | {name} | {f['count']} | {ex} |")
    else:
        out.append("None: every labelled question was answered correctly.")
    out += ["", "## Gold metrics", ""] + [f"- {k}: {_fmt(v)}" for k, v in d["gold"].items()]
    out += ["", "## LLM-judge scores (an opinion, not gold)", ""] + [
        f"- {k}: {_fmt(v)}" for k, v in d["judge"].items() if k.startswith("judge_")]
    out.append(f"- judge >= 0.9 faithful but wrong by gold labels: {d['judge_vs_gold']['judge_faithfulness_ge_0.9_but_gold_wrong']} answer(s)")
    out += ["", f"Citation flags: {d['citation_flags'] or 'none'}. Evaluator failures: {d['evaluation_failures']['count']}.", ""]
    return "\n".join(out)


def render_comparison(c: dict) -> str:
    out = [f"# Comparison: {c['current']['label']} vs {c['baseline']['label']}", "",
           f"Verdict: **{c['verdict']}**. {c['paired_questions']} paired questions; comparable: {c['comparable']}."]
    out += [f"- note: {n}" for n in c.get("notes", [])]
    if c.get("reason"):
        out.append(f"- {c['reason']}")
    if c.get("gold"):
        out += ["", f"## Gold metrics (95% CI at family-corrected alpha {c.get('alpha_per_metric', 0):.5f} per metric)", "",
                "| Metric | Stage | Baseline | Current | Delta | CI | Verdict |", "|---|---|---|---|---|---|---|"]
        for g in c["gold"]:
            out.append(f"| {g['metric']} | {g['stage']} | {g['baseline']:.3f} | {g['current']:.3f} | {g['delta']:+.3f} | "
                       f"[{g['ci'][0]:+.3f}, {g['ci'][1]:+.3f}] | {g['verdict'].replace('_', ' ')} |")
    if c.get("judge"):
        out += ["", "## LLM-judge scores (reported, never used to call a regression)", "",
                "| Metric | Delta | CI |", "|---|---|---|"]
        for j in c["judge"]:
            out.append(f"| {j['metric']} | {j['delta']:+.3f} | [{j['ci'][0]:+.3f}, {j['ci'][1]:+.3f}] |")
    flagged = [x for x in c.get("latency", []) if x.get("verdict") == "regression"]
    out += ["", "## Latency (per-question stage timings)", ""]
    if c.get("latency"):
        out += ["| Key | Stage | Baseline p95 ms | Current p95 ms | Ratio | Verdict |", "|---|---|---|---|---|---|"]
        for x in c["latency"]:
            if x.get("verdict") == "insufficient_data":
                continue
            out.append(f"| {x['key']} | {x['stage']} | {x['baseline_p95']:.0f} | {x['current_p95']:.0f} | {x['ratio_p95']} | {x['verdict']} |")
    out.append(f"\n{len(flagged)} latency regression(s) flagged.")
    if c.get("versions_changed"):
        out += ["", "## Versions that differ", ""] + [f"- {k}: {v['baseline']} -> {v['current']}" for k, v in c["versions_changed"].items()]
    out += [""]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("report", type=Path)
    ap.add_argument("--baseline", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None, help="path prefix for .json/.md output")
    args = ap.parse_args()

    cur = _load(args.report)
    d = quality.diagnose_report(cur)
    text = render_diagnosis(str(cur.get("label") or args.report.stem), d)
    payload: dict = {"diagnosis": d}
    code = 0
    if args.baseline is not None:
        c = quality.compare_reports(cur, _load(args.baseline))
        text += "\n" + render_comparison(c)
        payload["comparison"] = c
        code = 1 if c.get("verdict") == "regression" else 0
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.with_suffix(".json").write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        args.out.with_suffix(".md").write_text(text, encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
