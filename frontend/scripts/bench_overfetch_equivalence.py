"""Does document-scoped over-fetch return what the exact filtered query returns, on REAL questions?

For every benchmark question (embedded with the platform's own embedding endpoint) and each document of
the collection, compare three answers to "the top-k of this document":

  exact   brute force over every vector of the partition (numpy) -- ground truth for the index
  filter  the metadata-filtered Chroma query (the old behaviour; `vector_doc_filter_mode=filter`)
  fast    the over-fetch path (`vector_doc_filter_mode=auto`)

and the latency of the last two. Run on a COPY of the data directory.

    python scripts/bench_overfetch_equivalence.py --data-dir <COPY> --collection coll_xxx \
        --items benchmarks/ai_collection/items.json --out benchmarks/vector/overfetch_equivalence.json
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

BACKEND = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--collection", required=True)
    ap.add_argument("--items", required=True)
    ap.add_argument("--top-k", type=int, default=20)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    data = Path(args.data_dir)
    os.environ["CHROMA_DB_DIR"] = str(data / "chroma_db")
    os.environ["METADATA_DB_PATH"] = str(data / "metadata.db")
    sys.path.insert(0, str(BACKEND))
    from app.core.config import get_settings
    from app.core.llm_client import embed_text
    from app.db.vector_store import get_vector_store

    vs = get_vector_store()
    ev = get_settings().embedding_version
    handle = vs._partition_for(args.collection, ev, create=False)
    allv = handle.get(include=["embeddings", "metadatas"])
    mat = np.array(allv["embeddings"], dtype="float32")
    mat /= np.linalg.norm(mat, axis=1, keepdims=True)
    ids = allv["ids"]
    docs = [(m or {}).get("document_id") for m in allv["metadatas"]]
    doc_list = sorted({d for d in docs if d})
    sizes = {d: docs.count(d) for d in doc_list}
    items = json.loads(Path(args.items).read_text(encoding="utf-8"))
    K = args.top_k
    print(f"{len(ids)} vectors, {len(doc_list)} documents {sizes}, {len(items)} questions")

    import app.core.config as cfg

    real = cfg.get_settings

    class _Proxy:
        """The real settings, with one field overridden."""

        def __init__(self, mode):
            self._mode = mode

        def __getattr__(self, name):
            return self._mode if name == "vector_doc_filter_mode" else getattr(real(), name)

    def set_mode(mode: str):
        cfg.get_settings = lambda: _Proxy(mode)

    rows = []
    t_embed = []
    for it in items:
        t = time.perf_counter()
        q = np.array(embed_text(it["question"]), dtype="float32")
        t_embed.append((time.perf_counter() - t) * 1000)
        qn = q / np.linalg.norm(q)
        for doc in doc_list:
            idx = [i for i, d in enumerate(docs) if d == doc]
            sims = mat[idx] @ qn
            exact = {ids[idx[j]] for j in np.argsort(-sims)[:K]}
            lat = {}
            got = {}
            for mode in ("filter", "auto"):
                set_mode(mode)
                t = time.perf_counter()
                out = vs.search(list(map(float, q)), K, args.collection, document_id=doc, embedding_version=ev)
                lat[mode] = (time.perf_counter() - t) * 1000
                got[mode] = {c.chunk_id for c in out}
                assert all(c.document_id == doc for c in out)
            rows.append({
                "q": it["id"], "doc": doc, "doc_vectors": sizes[doc],
                "filter_vs_exact": len(got["filter"] & exact) / max(1, len(exact)),
                "fast_vs_exact": len(got["auto"] & exact) / max(1, len(exact)),
                "fast_vs_filter": len(got["auto"] & got["filter"]) / max(1, len(got["filter"])),
                "n_filter": len(got["filter"]), "n_fast": len(got["auto"]),
                "filter_ms": lat["filter"], "fast_ms": lat["auto"],
            })
    cfg.get_settings = real

    def pct(v, q):
        s = sorted(v)
        return round(s[min(len(s) - 1, int(round(q * (len(s) - 1))))], 1)

    summary = {"questions": len(items), "documents": sizes, "pairs": len(rows), "top_k": K,
               "embedding_ms_p50": pct(t_embed, .5), "store_stats": vs.search_stats}
    for name in ("filter_vs_exact", "fast_vs_exact", "fast_vs_filter"):
        summary[name + "_mean"] = round(statistics.fmean(r[name] for r in rows), 4)
        summary[name + "_min"] = round(min(r[name] for r in rows), 3)
    for name in ("filter_ms", "fast_ms"):
        v = [r[name] for r in rows]
        summary[name] = {"p50": pct(v, .5), "p95": pct(v, .95), "p99": pct(v, .99), "max": round(max(v), 1)}
    by_doc = {}
    for d in doc_list:
        r = [x for x in rows if x["doc"] == d]
        by_doc[d] = {"vectors": sizes[d], "fast_vs_exact": round(statistics.fmean(x["fast_vs_exact"] for x in r), 4),
                     "filter_vs_exact": round(statistics.fmean(x["filter_vs_exact"] for x in r), 4),
                     "fast_ms_p50": pct([x["fast_ms"] for x in r], .5), "filter_ms_p50": pct([x["filter_ms"] for x in r], .5)}
    summary["by_document"] = by_doc
    print(json.dumps(summary, indent=1))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"summary": summary, "rows": rows}, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
