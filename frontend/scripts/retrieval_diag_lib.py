"""Shared helpers for retrieval diagnostics and ablations.

Everything here works on an ISOLATED COPY of the data directory (never the live stores):
`redirect_storage()` points every storage setting at the copy BEFORE `app.core.config` is
imported, exactly as scripts/run_collection_retrieval.py does.

What lives here
    * `open_context`      build the retrieval service + gold corpus for one collection
    * `install_embedding_cache`
                          a persistent on-disk cache for embedding calls, so an ablation sweep
                          of N configurations costs one remote embedding call per distinct
                          text instead of N. The cache key includes the embedding model.
    * `audit_gold`        does every gold fact have indexed evidence, and does that evidence
                          actually contain the answer? (a missing or mis-annotated gold
                          passage is NOT a retrieval failure)
    * `ranks_of`, `bootstrap_ci`, `paired_delta`
                          rank lookup and paired-bootstrap statistics for before/after claims
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import sqlite3
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

DEFAULT_COLLECTION = "coll_b41fdf7d552a"
DEFAULT_ITEMS = BACKEND / "benchmarks" / "ai_collection" / "items.json"
DEFAULT_DOC_MAP = BACKEND / "benchmarks" / "ai_collection" / "doc_map.json"


def redirect_storage(data_dir: Path) -> None:
    """Point every storage setting at `data_dir` (a COPY). Must run before app imports."""
    data_dir = Path(data_dir).resolve()
    os.environ.update({
        "UPLOAD_DIR": str(data_dir / "uploads"), "ASSETS_DIR": str(data_dir / "assets"),
        "CHROMA_DB_DIR": str(data_dir / "chroma_db"), "METADATA_DB_PATH": str(data_dir / "metadata.db"),
        "TRACE_LOG_PATH": str(data_dir / "traces.jsonl"),
        "TELEMETRY_DB_URL": "sqlite:///" + (data_dir / "telemetry.db").as_posix(),
        "SUMMARY_CACHE_PATH": str(data_dir / "summary_cache.db"),
        "CACHE_ENABLED": "false", "AUTH_ENABLED": "false",
    })
    # A diagnostic needs the COMPLETE candidate pool. The serving default (5 s per source) turns a
    # slow cold index or a busy shared embedding endpoint into a silently single-source "hybrid"
    # result; here a source that is slow must be waited for, and any fallback is recorded.
    os.environ.setdefault("RETRIEVAL_TIMEOUT_MS", "120000")


# ---------------------------------------------------------------------------
# Persistent embedding cache
# ---------------------------------------------------------------------------

class _EmbedCache:
    def __init__(self, path: Path, model: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, timeout=60)
        self._db.execute("CREATE TABLE IF NOT EXISTS emb (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        self._db.commit()
        self._lock = threading.Lock()
        self._model = model
        self.hits = 0
        self.misses = 0

    def _key(self, text: str) -> str:
        return hashlib.sha1(f"{self._model}\x00{text}".encode("utf-8")).hexdigest()

    def get_many(self, texts: list[str]) -> list[Optional[list[float]]]:
        out: list[Optional[list[float]]] = []
        with self._lock:
            for t in texts:
                row = self._db.execute("SELECT v FROM emb WHERE k=?", (self._key(t),)).fetchone()
                out.append(json.loads(row[0]) if row else None)
        return out

    def put_many(self, texts: list[str], vectors: list[list[float]]) -> None:
        with self._lock:
            self._db.executemany(
                "INSERT OR REPLACE INTO emb (k, v) VALUES (?, ?)",
                [(self._key(t), json.dumps(v)) for t, v in zip(texts, vectors)],
            )
            self._db.commit()


def install_embedding_cache(path: Path) -> _EmbedCache:
    """Wrap `llm_client.embed_texts` (and every module that already imported it by name) with
    an on-disk cache. Cached vectors are the provider's normalised output, so a hit is
    byte-identical to a fresh call."""
    from app.core import llm_client
    from app.core.config import get_settings

    cache = _EmbedCache(path, get_settings().embedding_model)
    original = llm_client.embed_texts

    def cached(texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        found = cache.get_many(list(texts))
        missing = [t for t, f in zip(texts, found) if f is None]
        if missing:
            fresh = original(missing)
            cache.put_many(missing, fresh)
            by_text = dict(zip(missing, fresh))
            cache.misses += len(missing)
        else:
            by_text = {}
        cache.hits += len(texts) - len(missing)
        return [f if f is not None else by_text[t] for t, f in zip(texts, found)]

    llm_client.embed_texts = cached
    for module in list(sys.modules.values()):
        if module is not llm_client and getattr(module, "embed_texts", None) is original:
            module.embed_texts = cached
    llm_client._embed_query_cached.cache_clear()
    return cache


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------

@dataclass
class NodeMeta:
    chunk_id: str
    document_id: str
    doc: str
    page: Optional[int]
    section_path: str
    node_type: str
    chars: int


@dataclass
class Ctx:
    data_dir: Path
    collection: str
    service: Any
    view: Any
    corpus: list
    items: list[dict]
    docs: dict[str, str]
    settings: Any
    meta: dict[str, NodeMeta] = field(default_factory=dict)
    cache: Optional[_EmbedCache] = None


def open_context(
    data_dir: Path, collection: str = DEFAULT_COLLECTION,
    items_paths: Optional[list[Path]] = None, doc_map_path: Path = DEFAULT_DOC_MAP,
    embed_cache: Optional[Path] = None,
) -> Ctx:
    redirect_storage(data_dir)
    cache = install_embedding_cache(embed_cache) if embed_cache else None
    import run_collection_benchmark as rcb
    import run_latency_benchmark as rlb
    import run_quality_eval as rq
    from app.core.config import get_settings

    # `get_settings` was first called inside install_embedding_cache only when a cache was
    # requested; either way storage is already redirected, so this reads the copy.
    settings = get_settings()
    doc_map = json.loads(Path(doc_map_path).read_text(encoding="utf-8"))
    docs = rcb.doc_ids(Path(data_dir) / "metadata.db", collection, doc_map)
    view = rq.CorpusView(Path(data_dir) / "metadata.db", docs)
    corpus = view.corpus(collection)
    items = rcb.load_items([Path(p) for p in (items_paths or [DEFAULT_ITEMS])])
    service = rlb.build_service(settings, settings.vector_index_partitioned)
    ctx = Ctx(Path(data_dir), collection, service, view, corpus, items, docs, settings, cache=cache)
    ctx.meta = load_node_meta(Path(data_dir) / "metadata.db", docs)
    return ctx


def load_node_meta(db: Path, docs: dict[str, str]) -> dict[str, NodeMeta]:
    by_doc_id = {did: name for name, did in docs.items()}
    c = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True, timeout=30)
    out: dict[str, NodeMeta] = {}
    for node_id, document_id, page, section, ntype, text, table in c.execute(
        "SELECT node_id, document_id, page_number, section_path, node_type, text, table_markdown FROM document_nodes"
    ):
        name = by_doc_id.get(document_id)
        if name is None:
            continue
        out[node_id] = NodeMeta(node_id, document_id, name, page, section or "", str(ntype),
                                len(text or "") + len(table or ""))
    return out


# ---------------------------------------------------------------------------
# Gold audit
# ---------------------------------------------------------------------------

def audit_gold(item: dict, ctx: Ctx) -> dict:
    """Is the gold for this question sound?

    A fact is `indexed` when at least one chunk contains all its anchor strings. It is
    `answer_present` when one of those anchor chunks also satisfies the fact's answer spec --
    if not, the anchor points at a passage that cannot by itself justify the answer, which is a
    gold-annotation problem (or a fact that needs two chunks) and must not be charged to
    retrieval. `broad` flags anchors so generic that many chunks match.
    """
    from app.services.evaluation.quality_eval import (
        answer_satisfies, chunk_matches_fact, has_answer_spec,
    )

    facts_out = []
    for f in item.get("facts", []):
        matches = [c for c in ctx.corpus if chunk_matches_fact(f, c.text, c.document)]
        answer_present = None
        if has_answer_spec(f):
            answer_present = any(answer_satisfies(f, c.text) for c in matches)
        locs = []
        for c in matches[:6]:
            m = ctx.meta.get(c.chunk_id)
            locs.append({"chunk_id": c.chunk_id, "doc": c.document,
                         "page": m.page if m else None, "section": (m.section_path if m else "")[:120]})
        status = "UNINDEXED" if not matches else ("ANSWER_NOT_IN_ANCHOR_CHUNK" if answer_present is False else "ok")
        facts_out.append({
            "id": f.get("id"), "doc": f.get("doc"), "anchor": f.get("anchor"),
            "answer": f.get("answer") or f.get("answer_all"),
            "n_matching_chunks": len(matches), "chunk_ids": [c.chunk_id for c in matches],
            "answer_present_in_anchor_chunk": answer_present, "broad": len(matches) > 4,
            "locations": locs, "status": status,
        })
    bad = [x for x in facts_out if x["status"] != "ok"]
    return {"facts": facts_out, "gold_ok": not bad,
            "gold_problem": ",".join(sorted({x["status"] for x in bad})) or None}


# ---------------------------------------------------------------------------
# Ranks and statistics
# ---------------------------------------------------------------------------

def ranks_of(ids: Iterable[str], gold: set[str]) -> Optional[int]:
    """1-based rank of the best-placed gold id in `ids`, else None."""
    for i, cid in enumerate(ids, start=1):
        if cid in gold:
            return i
    return None


def bootstrap_ci(values: list[float], n_boot: int = 4000, alpha: float = 0.05, seed: int = 7) -> tuple[float, float, float]:
    """(mean, lo, hi) percentile bootstrap CI of the mean."""
    if not values:
        return (float("nan"),) * 3
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(n_boot))
    return (sum(values) / n, means[int(alpha / 2 * n_boot)], means[int((1 - alpha / 2) * n_boot) - 1])


def paired_delta(a: list[float], b: list[float], n_boot: int = 4000, seed: int = 11) -> dict:
    """b - a over the SAME questions. Reports the mean paired difference, a bootstrap 95% CI,
    and win/loss/tie counts with a two-sided exact sign test p-value (ties dropped). A change
    is called credible only when the CI excludes zero AND the sign test agrees."""
    assert len(a) == len(b), "paired samples must align"
    diffs = [y - x for x, y in zip(a, b)]
    mean, lo, hi = bootstrap_ci(diffs, n_boot=n_boot, seed=seed)
    wins = sum(d > 1e-12 for d in diffs)
    losses = sum(d < -1e-12 for d in diffs)
    n = wins + losses
    p = 1.0
    if n:
        k = min(wins, losses)
        p = min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)
    credible = (lo > 0 or hi < 0) and p < 0.05
    return {"mean_delta": round(mean, 4), "ci95": [round(lo, 4), round(hi, 4)], "wins": wins, "losses": losses,
            "ties": len(diffs) - n, "sign_test_p": round(p, 4), "credible": bool(credible)}
