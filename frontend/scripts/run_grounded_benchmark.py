"""
CLI: run the grounded-synthesis benchmark against a LIVE running server.

Unlike run_retrieval_eval.py (which scores retrieval ranking directly
against the in-process retrieval service), this hits the real HTTP API end
to end, because what it measures — synthesis quality, claim support, no
hallucinated additions — only exists at the level of a full generated
answer. The target server must have CLAIM_VERIFICATION_ENABLED=true (and
ideally ANSWER_PLANNING_ENABLED/CITATION_ALIGNMENT_ENABLED=true) for the
`grounding` fields this script scores to be populated at all; against a
server with the flag off, every grounding-based check is skipped and only
must_not_claim / source-hit checks run.

Usage (from backend/), against a server already running e.g. on :8140:
    python scripts/run_grounded_benchmark.py \
        --dataset benchmarks/grounded_synthesis_benchmark.json \
        --base-url http://127.0.0.1:8140 \
        --report-json benchmarks/last_run_report.json

Dataset item schema — see benchmarks/grounded_synthesis_benchmark.json
and its README for the authoring guide:
    {
      "id": "...", "question": "...", "collection_id": "...",
      "document_id": "... (optional)", "question_type": "...",
      "expected_answer": "... (informational, not auto-graded)",
      "expected_sources": ["doc_id", ...],
      "must_not_claim": ["phrase that must NOT appear in the answer", ...]
    }

Three on-disk formats are supported, chosen by file extension, so a dataset
can grow past what's comfortable to hand-edit as one giant JSON array:
  .json  — a single JSON array of item objects (the original format).
  .jsonl — one item object per line (easy to append to / diff / generate).
  .csv   — one row per item, one column per field. `expected_sources` and
           `must_not_claim` are list-typed but CSV cells are not — encode
           them as a single cell with "|" between values (e.g.
           "doc_a|doc_b"); an empty cell means an empty list.
All three normalize to the same in-memory item shape, so score_item() and
everything downstream never has to know which format a dataset came from.

Scoring is intentionally conservative/mechanical (substring checks, source-
id membership, grounding fields the server already computed) — it does NOT
attempt automatic semantic grading against expected_answer. That field is
for a human reviewing --report-json, not for this script.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import sys

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.evaluation.citation_eval import citation_accuracy  # noqa: E402

_REQUIRED_FIELDS = ("id", "question", "collection_id")
_LIST_FIELDS = ("expected_sources", "must_not_claim")


def _normalize_item(raw: dict, index: int, *, from_csv: bool) -> dict:
    for field in _REQUIRED_FIELDS:
        if not raw.get(field):
            raise ValueError(f"Benchmark item at index {index} is missing required field {field!r}: {raw!r}")
    item = dict(raw)
    for field in _LIST_FIELDS:
        value = item.get(field)
        if from_csv:
            item[field] = [v.strip() for v in str(value or "").split("|") if v.strip()]
        elif value is None:
            item[field] = []
        elif not isinstance(value, list):
            raise ValueError(f"Benchmark item {item['id']!r} field {field!r} must be a list, got {value!r}")
    # Optional: where a correct answer must be cited from (see
    # app/services/evaluation/citation_eval.py). A list of objects in .json/.jsonl;
    # in .csv, one JSON-encoded cell.
    citations = item.get("expected_citations")
    if isinstance(citations, str):
        citations = json.loads(citations) if citations.strip() else []
    item["expected_citations"] = citations or []
    item.setdefault("question_type", "general")
    item.setdefault("document_id", None)
    item.setdefault("expected_answer", "")
    if from_csv and not item.get("document_id"):
        item["document_id"] = None
    return item


def load_dataset(path: str) -> list[dict]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Benchmark dataset not found: {path}")
    suffix = p.suffix.lower()

    if suffix == ".json":
        raw_items = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw_items, list):
            raise ValueError(f"{path}: a .json benchmark dataset must be a JSON array of items")
        return [_normalize_item(r, i, from_csv=False) for i, r in enumerate(raw_items)]

    if suffix == ".jsonl":
        raw_items = []
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines()):
            line = line.strip()
            if not line:
                continue
            raw_items.append(json.loads(line))
        return [_normalize_item(r, i, from_csv=False) for i, r in enumerate(raw_items)]

    if suffix == ".csv":
        with p.open(encoding="utf-8", newline="") as f:
            raw_items = [dict(row) for row in csv.DictReader(f)]
        return [_normalize_item(r, i, from_csv=True) for i, r in enumerate(raw_items)]

    raise ValueError(f"Unsupported benchmark dataset format {suffix!r} (expected .json, .jsonl, or .csv): {path}")


def run_item(client: httpx.Client, base_url: str, item: dict, answer_style: str) -> dict:
    payload = {
        "query": item["question"],
        "collection_id": item["collection_id"],
        "mode": "sync",
        "answer_style": answer_style,
    }
    if item.get("document_id"):
        payload["document_id"] = item["document_id"]
    resp = client.post(f"{base_url}/api/chat", json=payload, timeout=180)
    resp.raise_for_status()
    return resp.json()


def score_item(item: dict, response: dict) -> dict:
    answer = (response.get("answer") or "").lower()
    must_not_claim_hits = [p for p in item.get("must_not_claim", []) if p.lower() in answer]

    sources = response.get("sources") or []
    expected_sources = item.get("expected_sources") or []
    source_hit = (
        None if not expected_sources
        else any(s.get("document_id") in expected_sources for s in sources)
    )

    grounding = response.get("grounding")
    metrics = response.get("metrics") or {}
    return {
        "id": item["id"],
        "faithfulness": metrics.get("faithfulness"),
        "answer_relevance": metrics.get("answer_relevance"),
        "citation": citation_accuracy(sources, item.get("expected_citations")),
        "trace_id": response.get("trace_id"),
        "question_type": item.get("question_type"),
        "answer": response.get("answer"),
        "blocked": response.get("blocked"),
        "must_not_claim_violations": must_not_claim_hits,
        "source_hit": source_hit,
        "claim_count": grounding["claim_count"] if grounding else None,
        "supported_claim_count": grounding["supported_claim_count"] if grounding else None,
        "unsupported_claim_count": grounding["unsupported_claim_count"] if grounding else None,
        "contradicted_claim_count": grounding["contradicted_claim_count"] if grounding else None,
        "repair_attempts": grounding["repair_attempts"] if grounding else None,
        "verified": grounding["verified"] if grounding else None,
        "mcp_reason": (response.get("mcp_decision") or {}).get("reason"),
        "evaluation_status": (response.get("metrics") or {}).get("evaluation_status"),
        "latency_ms": response.get("latency_ms"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Grounded-synthesis benchmark runner (live server, end to end).")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8140")
    parser.add_argument("--answer-style", default="brief")
    parser.add_argument("--report-json")
    args = parser.parse_args()

    items = load_dataset(args.dataset)
    print(f"Loaded {len(items)} benchmark items from {args.dataset}")
    print(f"Target server: {args.base_url}\n")

    results: list[dict] = []
    with httpx.Client(verify=False) as client:
        for item in items:
            print(f"[{item['id']}] {item['question'][:70]}")
            try:
                response = run_item(client, args.base_url, item, args.answer_style)
            except Exception as exc:  # noqa: BLE001 — one bad item must not abort the run
                print(f"  ERROR: {exc}")
                results.append({"id": item["id"], "question_type": item.get("question_type"), "error": str(exc)})
                continue
            scored = score_item(item, response)
            results.append(scored)
            status = "OK"
            if scored["must_not_claim_violations"]:
                status = f"MUST_NOT_CLAIM VIOLATION: {scored['must_not_claim_violations']}"
            elif scored["source_hit"] is False:
                status = "SOURCE MISS"
            claims = f"{scored['supported_claim_count']}/{scored['claim_count']}" if scored["claim_count"] is not None else "n/a"
            print(f"  {status} | claims {claims} | verified={scored['verified']} | mcp={scored['mcp_reason']}")

    graded = [r for r in results if "error" not in r]
    n = len(graded)
    total_claims = sum(r["claim_count"] or 0 for r in graded)
    total_supported = sum(r["supported_claim_count"] or 0 for r in graded)
    violations = sum(1 for r in graded if r["must_not_claim_violations"])
    source_misses = sum(1 for r in graded if r["source_hit"] is False)
    grounded_success = sum(
        1 for r in graded
        if not r["must_not_claim_violations"]
        and r["source_hit"] is not False
        and r["verified"] is not False
    )

    print("\n=== Summary ===")
    print(f"Items run: {n}/{len(items)} (errors: {len(items) - n})")
    print(f"must_not_claim violations: {violations}")
    print(f"source misses: {source_misses}")
    if total_claims:
        print(f"claim_support_rate: {total_supported / total_claims:.3f} ({total_supported}/{total_claims})")
        print(f"unsupported_claim_rate: {(total_claims - total_supported) / total_claims:.3f}")
    else:
        print("claim_support_rate: n/a (no grounding data — is CLAIM_VERIFICATION_ENABLED on for this server?)")
    if n:
        print(f"grounded_answer_success_rate: {grounded_success / n:.3f} ({grounded_success}/{n})")
    cited = [r["citation"] for r in graded if r.get("citation")]
    if cited:
        print(
            f"citation_accuracy over {len(cited)} item(s): "
            f"recall {sum(c['recall'] for c in cited) / len(cited):.3f}, "
            f"precision {sum(c['precision'] for c in cited) / len(cited):.3f}"
        )
    else:
        print("citation_accuracy: n/a (no item declares expected_citations)")

    if args.report_json:
        Path(args.report_json).write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(f"\nWrote report -> {args.report_json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
