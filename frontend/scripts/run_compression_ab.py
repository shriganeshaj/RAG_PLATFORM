"""A/B the evidence-compression feature: token savings AND answer quality.

Compression is only worth keeping if it saves tokens WITHOUT making answers
worse, so this runs the same benchmark through several server configurations and
compares them on both axes.

    python scripts/run_compression_ab.py \\
        --dataset benchmarks/grounded_synthesis_benchmark.json --limit 10 \\
        --arms off,extractive,headroom --out benchmarks/compression_ab.json

Each arm starts its OWN server process on a free port with that arm's settings
(compression forced on for every eligible item via COMPRESSION_MODE=always, so
the arm actually exercises it), runs the items through the real HTTP API, and
shuts the server down. All arms run the grounded path (CLAIM_VERIFICATION_ENABLED),
because evidence compression does nothing without it. The `headroom` arm is skipped, loudly, when the
`headroom-ai` package is not installed.

Quality is measured per item as faithfulness and answer relevance (the platform's
own judge), must_not_claim violations, source hits and — for items that declare
`expected_citations` — citation recall/precision. Token savings come from the
generation span's own compression record in each trace.

DECISION RULE (printed and written to the output): an arm is KEEP only if, against
the first arm (the baseline),
    mean faithfulness   drops by <= --max-drop  (default 0.02)
    mean relevance      drops by <= --max-drop
    must_not_claim violations do not increase
    citation recall     does not drop by more than --max-drop (when graded)
    and it saves >= --min-savings of the prompt tokens (default 10%)
Anything else is DROP, with the failing reasons listed.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_grounded_benchmark as bench  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]

# Evidence compression only exists in the grounded path: it compresses the
# EvidenceItem list, and that list is only built when claim verification is on.
# With it off, "compression enabled" silently does nothing (an A/B of two
# identical runs — found the hard way). So every arm, baseline included, runs the
# grounded path, and the only thing that varies is compression.
BASE_ENV = {"CLAIM_VERIFICATION_ENABLED": "true"}

ARMS = {
    "off": {"EVIDENCE_COMPRESSION_ENABLED": "false"},
    "extractive": {
        "EVIDENCE_COMPRESSION_ENABLED": "true", "COMPRESSION_PROVIDER": "extractive",
        "COMPRESSION_MODE": "always",
    },
    "headroom": {
        "EVIDENCE_COMPRESSION_ENABLED": "true", "COMPRESSION_PROVIDER": "headroom",
        "COMPRESSION_MODE": "always",
    },
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _headroom_available() -> bool:
    try:
        import headroom  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


class Server:
    """One throwaway API server configured for a single arm."""

    def __init__(self, env: dict[str, str]):
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        full_env = {**os.environ, "AUTH_ENABLED": "false", "PYTHONIOENCODING": "utf-8", **BASE_ENV, **env}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(self.port), "--log-level", "warning"],
            cwd=BACKEND, env=full_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def wait_ready(self, timeout: float = 120.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("server exited during startup")
            try:
                if httpx.get(f"{self.url}/api/health", timeout=2).status_code == 200:
                    return
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1)
        raise TimeoutError("server did not become healthy")

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def _compression_stats(client: httpx.Client, base: str, trace_id: str) -> dict | None:
    try:
        trace = client.get(f"{base}/api/traces/{trace_id}", timeout=30).json()
        return ((trace.get("spans") or {}).get("generation") or {}).get("data", {}).get("compression")
    except Exception:  # noqa: BLE001
        return None


def run_arm(name: str, env: dict, items: list[dict], answer_style: str) -> dict:
    server = Server(env)
    results = []
    try:
        server.wait_ready()
        with httpx.Client(verify=False) as client:
            for item in items:
                try:
                    response = bench.run_item(client, server.url, item, answer_style)
                except Exception as exc:  # noqa: BLE001
                    print(f"  [{name}] {item['id']}: ERROR {exc}")
                    results.append({"id": item["id"], "error": str(exc)})
                    continue
                scored = bench.score_item(item, response)
                scored["compression"] = _compression_stats(client, server.url, response.get("trace_id", ""))
                results.append(scored)
                c = scored["compression"] or {}
                print(
                    f"  [{name}] {item['id']}: faith={scored['faithfulness']} rel={scored['answer_relevance']} "
                    f"tokens {c.get('tokens_before', '-')}->{c.get('tokens_after', '-')}"
                )
    finally:
        server.close()
    return {"arm": name, "results": results, "summary": summarize(results)}


def _mean(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None]
    return round(statistics.fmean(xs), 4) if xs else None


def summarize(results: list[dict]) -> dict:
    ok = [r for r in results if "error" not in r]
    comp = [r["compression"] for r in ok if r.get("compression")]
    before = sum(c.get("tokens_before", 0) for c in comp)
    after = sum(c.get("tokens_after", 0) for c in comp)
    cites = [r["citation"] for r in ok if r.get("citation")]
    return {
        "items": len(ok), "errors": len(results) - len(ok),
        "faithfulness": _mean([r["faithfulness"] for r in ok]),
        "answer_relevance": _mean([r["answer_relevance"] for r in ok]),
        "must_not_claim_violations": sum(1 for r in ok if r["must_not_claim_violations"]),
        "source_misses": sum(1 for r in ok if r["source_hit"] is False),
        "citation_recall": _mean([c["recall"] for c in cites]),
        "citation_precision": _mean([c["precision"] for c in cites]),
        "tokens_before": before, "tokens_after": after,
        "token_savings": round(1 - after / before, 4) if before else 0.0,
        "generation_ms": _mean([(r.get("latency_ms") or {}).get("generation_ms") for r in ok]),
    }


def decide(baseline: dict, arm: dict, max_drop: float, min_savings: float) -> dict:
    reasons = []

    def dropped(metric: str) -> bool:
        a, b = baseline.get(metric), arm.get(metric)
        return a is not None and b is not None and (a - b) > max_drop

    if dropped("faithfulness"):
        reasons.append(f"faithfulness {baseline['faithfulness']} -> {arm['faithfulness']}")
    if dropped("answer_relevance"):
        reasons.append(f"relevance {baseline['answer_relevance']} -> {arm['answer_relevance']}")
    if dropped("citation_recall"):
        reasons.append(f"citation recall {baseline['citation_recall']} -> {arm['citation_recall']}")
    if arm["must_not_claim_violations"] > baseline["must_not_claim_violations"]:
        reasons.append("more must_not_claim violations")
    if arm["token_savings"] < min_savings:
        reasons.append(f"saves only {arm['token_savings']:.1%} of prompt tokens (< {min_savings:.0%})")
    return {"decision": "KEEP" if not reasons else "DROP", "reasons": reasons}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--arms", default="off,extractive,headroom")
    ap.add_argument("--answer-style", default="brief")
    ap.add_argument("--max-drop", type=float, default=0.02)
    ap.add_argument("--min-savings", type=float, default=0.10)
    ap.add_argument("--out")
    args = ap.parse_args()

    items = bench.load_dataset(args.dataset)[: args.limit]
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    if "headroom" in arms and not _headroom_available():
        print("SKIPPING arm 'headroom': the headroom-ai package is not installed "
              "(pip install -r requirements/compression.txt).")
        arms.remove("headroom")
    if not arms or arms[0] != "off":
        print("note: the first arm is the baseline; use 'off' first for a meaningful comparison.")

    print(f"{len(items)} item(s) x arms {arms}\n")
    runs = []
    for name in arms:
        print(f"== arm: {name}")
        runs.append(run_arm(name, ARMS[name], items, args.answer_style))

    base = runs[0]["summary"]
    verdicts = {r["arm"]: decide(base, r["summary"], args.max_drop, args.min_savings) for r in runs[1:]}

    cols = ["arm", "items", "faithfulness", "answer_relevance", "citation_recall",
            "must_not_claim_violations", "token_savings", "generation_ms"]
    print("\n" + " | ".join(cols))
    print(" | ".join("---" for _ in cols))
    for r in runs:
        print(" | ".join(str(r["arm"] if c == "arm" else r["summary"].get(c)) for c in cols))
    print()
    for arm, v in verdicts.items():
        print(f"{arm}: {v['decision']}" + (f"  ({'; '.join(v['reasons'])})" if v["reasons"] else ""))

    if args.out:
        Path(args.out).write_text(json.dumps(
            {"dataset": args.dataset, "limit": args.limit, "runs": runs, "verdicts": verdicts,
             "rule": {"max_drop": args.max_drop, "min_savings": args.min_savings}},
            indent=2, default=str,
        ), encoding="utf-8")
        print(f"\nWrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
