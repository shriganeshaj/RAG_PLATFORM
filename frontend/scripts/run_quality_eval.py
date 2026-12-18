"""Quality evaluation: retrieval accuracy and grounded-answer quality, end to end.

Runs the REAL server (uvicorn, real embedding + LLM endpoints) against an
ISOLATED data directory, so a run never touches the live collections:

    1. start `uvicorn app.main:app` with every storage path pointed at --data-dir
       and the chosen --profile's feature flags in its environment
    2. ingest the benchmark corpus through the public upload API (once; a
       populated --data-dir is reused)
    3. POST each benchmark question to /api/chat (sync mode) with N workers
    4. read each response's trace to recover the retrieval ranking, then score
       everything with app.services.evaluation.quality_eval (deterministic,
       anchor-based; no LLM judge decides relevance or correctness)
    5. write a JSON + Markdown report

    python scripts/run_quality_eval.py --label baseline-default --profile default
    python scripts/run_quality_eval.py --label baseline-grounded --profile grounded
    python scripts/run_quality_eval.py --compare results/a.json results/b.json

Profiles are feature-flag bundles for the SERVER process:
    default     the deployment as configured in backend/.env (flags it leaves unset
                keep their code defaults -- claim verification etc. are OFF)
    grounded    CLAIM_VERIFICATION + ANSWER_PLANNING + CITATION_ALIGNMENT +
                ANSWER_REPAIR + RETRIEVAL_ROUTING all ON (the full pipeline)
    langgraph   grounded, on the LangGraph orchestrator

Caches are disabled in every profile (CACHE_ENABLED=false) so each question is a
cold measurement. Anything else can be set with --env KEY=VALUE.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app.services.evaluation.quality_eval import (  # noqa: E402
    RankedChunk, aggregate, aggregate_by_category, latency_summary, score_item,
)

DATASET_DEFAULT = BACKEND / "benchmarks" / "quality" / "quality_benchmark.json"
RESULTS_DIR = BACKEND / "benchmarks" / "quality" / "results"
EVAL_ROOT = BACKEND / "data" / "quality_eval"

GROUNDED_FLAGS = {
    "CLAIM_VERIFICATION_ENABLED": "true",
    "ANSWER_PLANNING_ENABLED": "true",
    "CITATION_ALIGNMENT_ENABLED": "true",
    "ANSWER_REPAIR_ENABLED": "true",
    "RETRIEVAL_ROUTING_ENABLED": "true",
}
PROFILES: dict[str, dict[str, str]] = {
    "default": {},
    "grounded": dict(GROUNDED_FLAGS),
    "langgraph": {**GROUNDED_FLAGS, "WORKFLOW_BACKEND": "langgraph"},
}
ALWAYS = {"CACHE_ENABLED": "false", "AUTH_ENABLED": "false", "RATE_LIMIT_ENABLED": "false",
          "APP_ENV": "development", "ENTITY_EXTRACTION_ENABLED": "false",
          "FOLLOWUP_SUGGESTIONS_ENABLED": "false"}


# ---------------------------------------------------------------------------
# Server lifecycle
# ---------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def server_env(data_dir: Path, profile_env: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    env.update({
        "UPLOAD_DIR": str(data_dir / "uploads"),
        "ASSETS_DIR": str(data_dir / "assets"),
        "CHROMA_DB_DIR": str(data_dir / "chroma_db"),
        "METADATA_DB_PATH": str(data_dir / "metadata.db"),
        "TRACE_LOG_PATH": str(data_dir / "traces.jsonl"),
        "TELEMETRY_DB_URL": "sqlite:///" + (data_dir / "telemetry.db").as_posix(),
        "SUMMARY_CACHE_PATH": str(data_dir / "summary_cache.db"),
        "SUMMARY_FAILURES_PATH": str(data_dir / "summary_failures.jsonl"),
        "PYTHONIOENCODING": "utf-8",
        "TF_CPP_MIN_LOG_LEVEL": "3",
    })
    env.update(ALWAYS)
    env.update(profile_env)
    env.update(extra)
    return env


def start_server(env: dict[str, str], port: int, log_path: Path, app_root: Path = BACKEND) -> subprocess.Popen:
    """`app_root` is the directory holding `app/` and `.env`. A baseline is run
    from a frozen COPY of the code, so editing the working tree while it runs
    cannot change what is being measured (lazy imports would pick the edits up)."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "w", encoding="utf-8")
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "warning"],
        cwd=str(app_root), env=env, stdout=log, stderr=subprocess.STDOUT,
    )


def wait_healthy(base: str, proc: Optional[subprocess.Popen], timeout: float = 180.0) -> dict:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"server exited early with code {proc.returncode}; see its log")
        try:
            r = httpx.get(f"{base}/api/health", timeout=5)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}"
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(1.0)
    raise RuntimeError(f"server did not become healthy in {timeout}s ({last})")


# ---------------------------------------------------------------------------
# Corpus ingestion through the public API
# ---------------------------------------------------------------------------

def _source_path(spec: dict, dataset_dir: Path) -> Optional[Path]:
    ref = spec["file"]
    if ref.startswith("@uploads/"):
        # A real document already on this deployment; resolved from the live
        # (non-eval) uploads directory and copied under its original filename.
        p = BACKEND / "data" / "uploads" / ref.split("/", 1)[1]
    else:
        p = dataset_dir / ref
    return p if p.exists() else None


def ingest_corpus(client: httpx.Client, dataset: dict, dataset_dir: Path, map_path: Path,
                  timeout: float = 900.0) -> dict:
    """Create one collection per benchmark collection and upload its documents.
    Idempotent: collections and documents are matched by name and reused."""
    existing_map = json.loads(map_path.read_text(encoding="utf-8")) if map_path.exists() else {}
    collections = {c["name"]: c for c in client.get("/api/collections").json()}
    result: dict[str, Any] = {"collections": {}, "documents": {}}

    pending: list[tuple[str, str, str]] = []  # (doc name, collection_id, document_id)
    for ckey, cspec in dataset["collections"].items():
        cname = f"qe-{ckey}"
        coll = collections.get(cname)
        if coll is None:
            r = client.post("/api/collections", json={"name": cname, "description": "quality eval"})
            r.raise_for_status()
            coll = r.json()
        cid = coll["id"]
        result["collections"][ckey] = cid
        docs_here = {d["filename"]: d for d in client.get("/api/documents", params={"collection_id": cid}).json()}
        for dspec in cspec["documents"]:
            src = _source_path(dspec, dataset_dir)
            if src is None:
                print(f"  [skip] {dspec['name']}: source file not available on this machine")
                continue
            filename = dspec.get("filename") or src.name
            doc = docs_here.get(filename)
            if doc is None:
                with open(src, "rb") as fh:
                    r = client.post("/api/upload", params={"collection_id": cid},
                                    files={"file": (filename, fh)}, timeout=120)
                r.raise_for_status()
                doc = r.json()
                print(f"  uploaded {filename} -> {doc['id']}")
            result["documents"][dspec["name"]] = doc["id"]
            pending.append((dspec["name"], cid, doc["id"]))

    deadline = time.time() + timeout
    while pending and time.time() < deadline:
        still = []
        for name, cid, did in pending:
            doc = client.get(f"/api/documents/{did}").json()
            status = doc.get("status")
            if status == "ready":
                continue
            if status == "failed":
                raise RuntimeError(f"ingestion of {name} failed: {doc.get('error')}")
            still.append((name, cid, did))
        pending = still
        if pending:
            time.sleep(3)
    if pending:
        raise RuntimeError(f"ingestion not finished after {timeout}s: {[p[0] for p in pending]}")
    map_path.write_text(json.dumps({**existing_map, **result}, indent=2), encoding="utf-8")
    return result


# ---------------------------------------------------------------------------
# Corpus view (for anchor-based relevance) and trace access
# ---------------------------------------------------------------------------

class CorpusView:
    """Read-only view of the eval data dir's metadata DB."""

    def __init__(self, db_path: Path, doc_names: dict[str, str]):
        self.db_path = db_path
        self.doc_by_id = {did: name for name, did in doc_names.items()}
        self._chunks: dict[str, RankedChunk] = {}
        self._by_collection: dict[str, list[RankedChunk]] = {}
        self._load()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True, timeout=30)
        c.row_factory = sqlite3.Row
        return c

    def _load(self) -> None:
        with self._conn() as c:
            for r in c.execute("SELECT node_id, document_id, collection_id, text, table_markdown FROM document_nodes"):
                name = self.doc_by_id.get(r["document_id"])
                if name is None:
                    continue
                text = r["text"] or ""
                if r["table_markdown"]:
                    text = f"{text}\n{r['table_markdown']}"
                chunk = RankedChunk(chunk_id=r["node_id"], document=name, text=text)
                self._chunks[chunk.chunk_id] = chunk
                self._by_collection.setdefault(r["collection_id"], []).append(chunk)

    def corpus(self, collection_id: str) -> list[RankedChunk]:
        return self._by_collection.get(collection_id, [])

    def chunk(self, chunk_id: str) -> Optional[RankedChunk]:
        return self._chunks.get(chunk_id)

    def ranked(self, chunk_ids: list[str]) -> list[RankedChunk]:
        return [self._chunks[c] for c in chunk_ids if c in self._chunks]

    def trace_spans(self, trace_id: str, retries: int = 10) -> dict:
        for _ in range(retries):
            with self._conn() as c:
                row = c.execute("SELECT spans_json FROM traces WHERE trace_id = ?", (trace_id,)).fetchone()
            if row:
                return json.loads(row["spans_json"])
            time.sleep(0.5)
        return {}


def _span_list(spans: dict, prefix: str, key: str) -> list[str]:
    """chunk ids from the LAST span named `prefix` or `prefix_attempt_N`
    (LangGraph retries write one span per attempt)."""
    names = [n for n in spans if n == prefix or n.startswith(prefix + "_attempt_")]
    if not names:
        return []
    last = sorted(names, key=lambda n: (len(n), n))[-1]
    data = spans[last].get("data") or {}
    return list(data.get(key) or [])


# ---------------------------------------------------------------------------
# Running the questions
# ---------------------------------------------------------------------------

def run_item(base: str, item: dict, collection_id: str, view: CorpusView, k: int, timeout: float) -> dict:
    started = time.perf_counter()
    try:
        r = httpx.post(f"{base}/api/chat", json={
            "query": item["question"], "collection_id": collection_id, "mode": "sync",
        }, timeout=timeout)
        wall_ms = (time.perf_counter() - started) * 1000.0
        if r.status_code != 200:
            return {"id": item["id"], "category": item["category"], "answerable": item.get("answerable", True),
                    "error": f"HTTP {r.status_code}: {r.text[:200]}", "wall_ms": wall_ms}
        resp = r.json()
    except Exception as exc:  # noqa: BLE001
        return {"id": item["id"], "category": item["category"], "answerable": item.get("answerable", True),
                "error": repr(exc)[:300], "wall_ms": (time.perf_counter() - started) * 1000.0}

    spans = view.trace_spans(resp["trace_id"])
    candidate_ids = _span_list(spans, "retrieval", "chunk_ids")
    post_rerank_ids = _span_list(spans, "rerank", "post_order") or candidate_ids
    sources = resp.get("sources") or []
    context = view.ranked([s["chunk_id"] for s in sources])
    source_chunks = {s["chunk_id"]: view.chunk(s["chunk_id"]) for s in sources if view.chunk(s["chunk_id"])}

    row = score_item(
        item, resp, candidates=view.ranked(candidate_ids), post_rerank=view.ranked(post_rerank_ids),
        context=context, corpus=view.corpus(collection_id), source_chunks=source_chunks, k=k,
    )
    row["wall_ms"] = round(wall_ms, 1)
    row["latency_ms"] = resp.get("latency_ms") or {}
    row["trace_id"] = resp["trace_id"]
    row["answer"] = resp.get("answer", "")
    row["question"] = item["question"]
    row["n_sources"] = len(sources)
    row["no_answer_reason"] = resp.get("no_answer_reason")
    return row


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

HEADLINE = [
    ("answer_accuracy", "answer accuracy (all)"),
    ("answer_fact_recall", "answer fact recall"),
    ("cand_recall", "retrieval recall@K (chunk)"),
    ("cand_fact_coverage", "retrieval fact coverage@K"),
    ("cand_precision", "retrieval precision@K"),
    ("cand_mrr", "retrieval MRR"),
    ("cand_ndcg", "retrieval nDCG@K"),
    ("rerank_fact_coverage", "post-rerank fact coverage@K"),
    ("context_recall", "context recall (final)"),
    ("context_precision", "context precision (final)"),
    ("judge_faithfulness", "faithfulness (LLM judge)"),
    ("judge_answer_relevance", "answer relevance (LLM judge)"),
    ("citation_precision", "citation precision"),
    ("citation_recall", "citation recall"),
    ("answers_with_citations", "answers carrying a citation"),
    ("invalid_citation_markers", "invalid citation markers"),
    ("conflict_flagged_rate", "conflict surfaced+flagged"),
    ("gap_acknowledged_rate", "missing subject acknowledged"),
    ("correct_abstention_rate", "correct abstention (unanswerable)"),
    ("hallucinated_answer_rate", "hallucinated answer (unanswerable)"),
    ("false_abstention_rate", "false abstention (answerable)"),
    ("must_not_claim_violations", "must_not_claim violations"),
]


def _fmt(v: Any) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def write_markdown(report: dict, path: Path) -> None:
    ov = report["overall"]
    lines = [f"# Quality evaluation: {report['label']}", "",
             f"- profile: `{report['profile']}`  - run at {report['finished_at']}",
             f"- questions: {ov['n']} ({ov['n_answerable']} answerable, {ov['n_unanswerable']} unanswerable); "
             f"errors: {report['n_errors']}",
             f"- K = {report['k']}; dataset: `{report['dataset']}`", "",
             "## Overall", "", "| metric | value |", "|---|---|"]
    for key, label in HEADLINE:
        lines.append(f"| {label} | {_fmt(ov.get(key))} |")
    lines += ["", "## By category", ""]
    cats = list(report["by_category"])
    cols = ["n", "answer_accuracy", "answer_fact_recall", "cand_fact_coverage", "cand_mrr", "context_precision",
            "citation_precision", "judge_faithfulness"]
    lines.append("| category | " + " | ".join(cols) + " |")
    lines.append("|---|" + "---|" * len(cols))
    for cat in cats:
        a = report["by_category"][cat]
        lines.append(f"| {cat} | " + " | ".join(_fmt(a.get(c)) for c in cols) + " |")
    lines += ["", "## Latency (ms)", "", "| stage | n | mean | p50 | p90 | p95 | max |", "|---|---|---|---|---|---|---|"]
    for stage, s in report["latency"].items():
        lines.append(f"| {stage} | {s['n']} | {s['mean']} | {s['p50']} | {s['p90']} | {s['p95']} | {s['max']} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


LATENCY_STAGES = (
    "wall_ms", "retrieval_ms", "rerank_ms", "evidence_manifest_ms", "generation_ms",
    "evaluation_ms", "claim_verification_ms",
)
CATEGORY_COLUMNS = ("answer_accuracy", "cand_fact_coverage", "context_precision", "citation_precision")


def _delta(a, b) -> str:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return f"{b - a:+.3f}"
    return ""


def compare_markdown(reports: list[dict]) -> str:
    """Side-by-side tables for two or more saved reports; with exactly two, a
    delta column (second minus first). Everything is read from the reports."""
    labels = [r["label"] for r in reports]
    two = len(reports) == 2
    head = "| metric | " + " | ".join(labels) + (" | delta |" if two else " |")
    rule = "|---|" + "---|" * (len(labels) + (1 if two else 0))
    lines = ["### Overall", "", head, rule]
    for key, label in HEADLINE:
        vals = [r["overall"].get(key) for r in reports]
        row = f"| {label} | " + " | ".join(_fmt(v) for v in vals)
        row += (f" | {_delta(vals[0], vals[1])} |" if two else " |")
        lines.append(row)

    lines += ["", "### By category (answer accuracy / fact coverage@K / context precision)", ""]
    cats = sorted({c for r in reports for c in r["by_category"]})
    lines.append("| category | n | " + " | ".join(labels) + " |")
    lines.append("|---|---|" + "---|" * len(labels))
    for cat in cats:
        n = next((r["by_category"][cat]["n"] for r in reports if cat in r["by_category"]), 0)
        cells = []
        for r in reports:
            a = r["by_category"].get(cat, {})
            cells.append(" / ".join(_fmt(a.get(k)) for k in ("answer_accuracy", "cand_fact_coverage", "context_precision")))
        lines.append(f"| {cat} | {n} | " + " | ".join(cells) + " |")

    lines += ["", "### Latency, p50 / p95 (ms)", "", "| stage | " + " | ".join(labels) + (" | p50 delta |" if two else " |"),
              "|---|" + "---|" * (len(labels) + (1 if two else 0))]
    for stage in LATENCY_STAGES:
        stats = [r["latency"].get(stage) for r in reports]
        if not any(stats):
            continue
        cells = [f"{x['p50']:.0f} / {x['p95']:.0f}" if x else "n/a" for x in stats]
        row = f"| {stage} | " + " | ".join(cells)
        if two and stats[0] and stats[1]:
            row += f" | {stats[1]['p50'] - stats[0]['p50']:+.0f} |"
        elif two:
            row += " | |"
        else:
            row += " |"
        lines.append(row)
    return "\n".join(lines) + "\n"


def restrict_to_common(reports: list[dict]) -> list[dict]:
    """Re-aggregate every report over only the question ids ALL of them answered, so
    runs made against different versions of the benchmark compare like with like."""
    common = set.intersection(*[{r["id"] for r in rep["rows"] if not r.get("error")} for rep in reports])
    out = []
    for rep in reports:
        rows = [r for r in rep["rows"] if r["id"] in common and not r.get("error")]
        samples = [{"wall_ms": r["wall_ms"], **{k: v for k, v in (r.get("latency_ms") or {}).items()
                                                 if isinstance(v, (int, float))}} for r in rows]
        out.append({**rep, "rows": rows, "overall": aggregate(rows), "by_category": aggregate_by_category(rows),
                    "latency": latency_summary(samples), "label": f"{rep['label']} (n={len(rows)})"})
    return out


def compare(paths: list[Path], markdown_out: Optional[Path] = None, only_common: bool = False) -> int:
    reports = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    if only_common:
        reports = restrict_to_common(reports)
    labels = [r["label"] for r in reports]
    print(f"{'metric':44s} " + " ".join(f"{l[:18]:>18s}" for l in labels) + ("   delta" if len(reports) == 2 else ""))
    for key, label in HEADLINE:
        vals = [r["overall"].get(key) for r in reports]
        cells = " ".join(f"{_fmt(v):>18s}" for v in vals)
        delta = _delta(vals[0], vals[1]) if len(vals) == 2 else ""
        print(f"{label:44s} {cells}  {delta}")
    print()
    for stage in LATENCY_STAGES:
        cells = []
        for r in reports:
            st = r["latency"].get(stage)
            cells.append(f"{st['p50']:>9.0f}/{st['p95']:<8.0f}" if st else f"{'n/a':>18s}")
        if any("n/a" not in c for c in cells):
            print(f"{stage + ' p50/p95':44s} " + " ".join(cells))
    if markdown_out is not None:
        markdown_out.write_text(compare_markdown(reports), encoding="utf-8")
        print(f"\nwrote {markdown_out}")
    return 0


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--label", default="run")
    ap.add_argument("--profile", choices=sorted(PROFILES), default="default")
    ap.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="extra server env (repeatable)")
    ap.add_argument("--dataset", type=Path, default=DATASET_DEFAULT)
    ap.add_argument("--data-dir", type=Path, default=EVAL_ROOT / "main",
                    help="isolated storage for the eval server (ingested once, then reused)")
    ap.add_argument("--base-url", default=None, help="use an already-running server instead of starting one")
    ap.add_argument("--app-root", type=Path, default=BACKEND,
                    help="directory containing app/ and .env to serve (a frozen snapshot, for baselines)")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--timeout", type=float, default=420.0)
    ap.add_argument("--ingest-timeout", type=float, default=900.0,
                    help="seconds to wait for every document to finish ingesting (a very long book needs more)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--categories", nargs="*", default=None)
    ap.add_argument("--ids", nargs="*", default=None)
    ap.add_argument("--ingest-only", action="store_true")
    ap.add_argument("--out-dir", type=Path, default=RESULTS_DIR)
    ap.add_argument("--compare", nargs="+", type=Path, default=None, help="compare saved JSON reports and exit")
    ap.add_argument("--compare-md", type=Path, default=None, help="with --compare: also write a Markdown comparison here")
    ap.add_argument("--only-common", action="store_true", help="with --compare: score only the question ids every report answered")
    args = ap.parse_args()

    if args.compare:
        return compare(args.compare, args.compare_md, args.only_common)

    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    dataset_dir = args.dataset.parent
    items = dataset["items"]
    if args.categories:
        items = [i for i in items if i["category"] in args.categories]
    if args.ids:
        items = [i for i in items if i["id"] in args.ids]
    if args.limit:
        items = items[: args.limit]

    extra = dict(e.split("=", 1) for e in args.env)
    data_dir: Path = args.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    proc: Optional[subprocess.Popen] = None
    if args.base_url:
        base = args.base_url.rstrip("/")
    else:
        port = _free_port()
        base = f"http://127.0.0.1:{port}"
        env = server_env(data_dir, PROFILES[args.profile], extra)
        proc = start_server(env, port, data_dir / f"server_{args.label}.log", args.app_root)
    try:
        health = wait_healthy(base, proc)
        print(f"server up at {base} (profile={args.profile}, data={data_dir})")
        with httpx.Client(base_url=base, timeout=60) as client:
            ingest = ingest_corpus(client, dataset, dataset_dir, data_dir / "ingest_map.json", timeout=args.ingest_timeout)
        print(f"corpus ready: {len(ingest['documents'])} documents in {len(ingest['collections'])} collections")
        if args.ingest_only:
            return 0

        view = CorpusView(data_dir / "metadata.db", ingest["documents"])
        # Gold-set sanity: a question whose anchors match nothing in the ingested
        # corpus cannot be scored fairly (the document parsed differently than the
        # benchmark assumes), and must be reported rather than silently scored 0.
        unmatched = []
        from app.services.evaluation.quality_eval import relevant_chunk_ids
        for it in items:
            if it.get("answerable", True) and it.get("facts"):
                for f in it["facts"]:
                    if not relevant_chunk_ids([f], view.corpus(ingest["collections"][it["collection"]])):
                        unmatched.append(f"{it['id']}/{f['id']}")
        if unmatched:
            print(f"WARNING: {len(unmatched)} gold fact(s) match no ingested chunk: {unmatched}")

        rows: list[dict] = []
        t_start = time.time()
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = {
                pool.submit(run_item, base, it, ingest["collections"][it["collection"]], view, args.k, args.timeout): it
                for it in items
            }
            for n, fut in enumerate(as_completed(futures), start=1):
                row = fut.result()
                rows.append(row)
                flag = "ERR" if row.get("error") else ("ok " if row.get("answer_correct") else "BAD")
                print(f"[{n:3d}/{len(items)}] {flag} {row['id']:12s} {row.get('wall_ms', 0) / 1000:6.1f}s  "
                      f"{(row.get('error') or '')[:80]}")
        rows.sort(key=lambda r: r["id"])
        scored = [r for r in rows if not r.get("error")]

        latency_samples = [{"wall_ms": r["wall_ms"], **{k: v for k, v in (r.get("latency_ms") or {}).items()
                                                        if isinstance(v, (int, float))}} for r in scored]
        report = {
            "label": args.label, "profile": args.profile, "k": args.k,
            "dataset": str(args.dataset.relative_to(BACKEND)) if args.dataset.is_relative_to(BACKEND) else str(args.dataset),
            "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
            "elapsed_s": round(time.time() - t_start, 1),
            "concurrency": args.concurrency,
            "server_env": {**ALWAYS, **PROFILES[args.profile], **extra},
            "versions": health.get("versions"),
            "n_errors": len(rows) - len(scored),
            "unmatched_gold_facts": unmatched,
            "overall": aggregate(scored),
            "by_category": aggregate_by_category(scored),
            "latency": latency_summary(latency_samples),
            "rows": rows,
        }
        args.out_dir.mkdir(parents=True, exist_ok=True)
        out_json = args.out_dir / f"{args.label}.json"
        out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        write_markdown(report, args.out_dir / f"{args.label}.md")
        print(f"\nwrote {out_json}")
        for key, label in HEADLINE:
            print(f"  {label:44s} {_fmt(report['overall'].get(key))}")
        return 0
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
