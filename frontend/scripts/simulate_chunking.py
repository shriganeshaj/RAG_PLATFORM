"""Offline chunking simulation for the plain-text documents of the collection benchmark.

Re-chunks each `.txt` document with candidate (strategy, size, overlap) settings -- using the
real `chunk_text` + `finalize_chunks` -- and reports, WITHOUT embedding anything:

    * chunk count and token-size distribution (a proxy for prompt size and embedding focus)
    * gold-anchor survival: how many gold facts still have a chunk that contains ALL of the
      fact's anchor strings, and how many of those chunks also contain the answer. A chunker
      that splits an anchored passage in two makes the benchmark's gold UNINDEXED for that
      configuration; that must be known before a re-index, and it is a property of the
      configuration, not a retrieval failure.

    python scripts/simulate_chunking.py --data-dir data/ai_bench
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

TXT_DOCS = ("adv", "basic", "coding", "sysdesign")

CONFIGS = [
    ("recursive", 800, 100),   # production default
    ("recursive", 400, 50),
    ("recursive", 300, 40),
    ("outline", 800, 100),
    ("outline", 600, 80),
    ("outline", 512, 64),
    ("outline", 400, 50),
    ("outline", 320, 40),
]


def chunk_doc(text: str, strategy: str, size: int, overlap: int, min_tokens: int = 120) -> list[str]:
    from app.services.ingestion.chunker import chunk_text
    from app.services.ingestion.structure import PrepStats, finalize_chunks
    return finalize_chunks(chunk_text(text, size, overlap, strategy=strategy), size, min_tokens, PrepStats())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, required=True)
    ap.add_argument("--collection", default=L.DEFAULT_COLLECTION)
    ap.add_argument("--out", type=Path, default=BACKEND / "benchmarks" / "ai_collection" / "results" / "ablations" / "chunking_simulation.json")
    args = ap.parse_args()

    ctx = L.open_context(args.data_dir, args.collection)
    from app.core.tokens import count_tokens
    from app.services.evaluation.quality_eval import RankedChunk, answer_satisfies, chunk_matches_fact, has_answer_spec

    import sqlite3
    c = sqlite3.connect(f"file:{(args.data_dir / 'metadata.db').as_posix()}?mode=ro", uri=True)
    files = {name: r for name in TXT_DOCS for r in [c.execute(
        "SELECT id, filename FROM documents WHERE id=?", (ctx.docs[name],)).fetchone()]}
    texts = {}
    for name, (doc_id, filename) in files.items():
        path = args.data_dir / "uploads" / f"{doc_id}{Path(filename).suffix}"
        texts[name] = path.read_text(encoding="utf-8", errors="ignore")

    facts = [(it["id"], f) for it in ctx.items if it.get("answerable", True) for f in it["facts"] if f["doc"] in TXT_DOCS]
    print(f"{len(facts)} gold facts on {len(TXT_DOCS)} text documents\n")

    rows = []
    for strategy, size, overlap in CONFIGS:
        per_doc = {name: chunk_doc(texts[name], strategy, size, overlap) for name in TXT_DOCS}
        chunks = [RankedChunk(f"{n}:{i}", n, t) for n, ts in per_doc.items() for i, t in enumerate(ts)]
        toks = [count_tokens(ch.text) for ch in chunks]
        survive = answer_ok = 0
        broken = []
        for qid, f in facts:
            matching = [ch for ch in chunks if chunk_matches_fact(f, ch.text, ch.document)]
            if matching:
                survive += 1
                if not has_answer_spec(f) or any(answer_satisfies(f, ch.text) for ch in matching):
                    answer_ok += 1
            else:
                broken.append(qid)
        toks_sorted = sorted(toks)
        row = {
            "config": f"{strategy} {size}/{overlap}", "n_chunks": len(chunks),
            "per_doc": {n: len(v) for n, v in per_doc.items()},
            "tokens_mean": round(statistics.mean(toks)), "tokens_p50": toks_sorted[len(toks) // 2],
            "tokens_p90": toks_sorted[int(len(toks) * 0.9)], "tokens_max": toks_sorted[-1],
            "gold_anchor_survival": f"{survive}/{len(facts)}", "gold_answer_present": f"{answer_ok}/{len(facts)}",
            "broken_fact_questions": sorted(set(broken)),
        }
        rows.append(row)
        print(f"{row['config']:18s} chunks={row['n_chunks']:4d} tok mean/p50/p90/max={row['tokens_mean']}/{row['tokens_p50']}/"
              f"{row['tokens_p90']}/{row['tokens_max']}  anchors={row['gold_anchor_survival']} answer={row['gold_answer_present']}"
              f"  broken={row['broken_fact_questions']}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
