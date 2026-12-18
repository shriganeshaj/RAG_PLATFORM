"""
Durable, content-addressed cache for summarization LLM calls.

Every call is stored the moment it returns, keyed by a hash of everything that
determines its output: the system prompt, the user content, the output budget,
and the model. Consequences:

  - A killed or restarted run resumes where it stopped: completed calls are
    cache hits and cost nothing.
  - Re-running an unchanged document makes no LLM calls at all.
  - Editing one section changes only that section's key, so only it is redone.
  - Changing the prompt or the model changes every key, so stale summaries can
    never be served under a new configuration.

Stored in SQLite (stdlib, transactional, safe across the worker threads that
summarize in parallel). Writes are committed per row, which is the point: the
unit of loss on a crash is one in-flight call, not the whole run.
"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

from app.core import redis_client
from app.core.logger import get_logger

logger = get_logger(__name__)


def cache_key(model: str, system: str, user: str, max_tokens: int) -> str:
    """Stable key over every input that can change the model's output."""
    h = hashlib.sha256()
    for part in (model, str(max_tokens), system, user):
        h.update(part.encode("utf-8"))
        h.update(b"\x1f")  # unit separator: "ab"+"c" must not collide with "a"+"bc"
    return h.hexdigest()


class SummaryCache:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS summary_calls ("
            " key TEXT PRIMARY KEY,"
            " model TEXT NOT NULL,"
            " output TEXT NOT NULL,"
            " created_at REAL NOT NULL)"
        )
        # Columns added after v1 of the table: migrate in place, never drop data.
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(summary_calls)")}
        for col in ("prompt_version", "level", "doc_id"):
            if col not in cols:
                self._conn.execute(f"ALTER TABLE summary_calls ADD COLUMN {col} TEXT DEFAULT ''")
        # The dead-letter queue. It keeps the FULL prompt, so a failed item can be
        # retried on its own without re-reading or re-parsing the document.
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS summary_failures ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " ts REAL NOT NULL, doc_id TEXT DEFAULT '', level TEXT DEFAULT '',"
            " system TEXT NOT NULL, user TEXT NOT NULL, max_tokens INTEGER NOT NULL,"
            " error TEXT DEFAULT '', attempts INTEGER NOT NULL DEFAULT 1,"
            " resolved INTEGER NOT NULL DEFAULT 0)"
        )
        # Finished summaries, addressable by (document, level, name): this is what a
        # "summarize the book / Adi Parva" question is answered from, instead of
        # re-running retrieval. `chunk_count` is the staleness guard: a document
        # re-ingested into a different shape no longer matches it.
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS document_summaries ("
            " doc_id TEXT NOT NULL, level TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',"
            " summary TEXT NOT NULL, prompt_version TEXT DEFAULT '', model TEXT DEFAULT '',"
            " chunk_count INTEGER DEFAULT 0, page_start INTEGER DEFAULT 0, page_end INTEGER DEFAULT 0,"
            " created_at REAL NOT NULL, PRIMARY KEY (doc_id, level, name))"
        )
        self._conn.commit()
        self.hits = 0
        self.misses = 0
        self.redis_hits = 0

    # -- two tiers: Redis (fast, may lose entries) over SQLite (durable) -----
    #
    # Reads go Redis -> SQLite, and a SQLite hit re-warms Redis, so a flushed or
    # restarted Redis only costs speed, never a summary. Writes are cache-aside in
    # the safe order: SQLite first (commit), THEN Redis with a TTL — if the process
    # dies between the two, the durable copy already exists.

    def _redis_key(self, key: str) -> str:
        return redis_client.key("llm", key)

    def _redis_ttl(self) -> int:
        from app.core.config import get_settings

        return int(getattr(get_settings(), "redis_cache_ttl_seconds", 7 * 24 * 3600))

    def get(self, key: str) -> Optional[str]:
        fast = redis_client.safely(lambda r: r.get(self._redis_key(key)))
        if fast is not None:
            self.hits += 1
            self.redis_hits += 1
            redis_client.stats().lookup("llm_cache", True)
            return fast
        with self._lock:
            row = self._conn.execute(
                "SELECT output FROM summary_calls WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            self.misses += 1
            redis_client.stats().lookup("llm_cache", False)
            return None
        self.hits += 1
        redis_client.stats().lookup("llm_cache", False)   # a durable-tier hit is still a Redis miss
        out = row[0]
        redis_client.safely(lambda r: r.set(self._redis_key(key), out, ex=self._redis_ttl()))
        return out

    def put(
        self, key: str, model: str, output: str, *,
        prompt_version: str = "", level: str = "", doc_id: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO summary_calls "
                "(key, model, output, created_at, prompt_version, level, doc_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, model, output, time.time(), prompt_version, level, doc_id),
            )
            self._conn.commit()
        redis_client.safely(lambda r: r.set(self._redis_key(key), output, ex=self._redis_ttl()))

    def purge_older_than(self, cutoff_epoch: float) -> int:
        """Retention: drop cached LLM calls and RESOLVED dead-letter rows older than
        the cutoff. Deliberately leaves `document_summaries` (the finished summaries
        users read; they go when their document is deleted) and unresolved failures
        (someone still has to retry those)."""
        with self._lock:
            n = self._conn.execute(
                "DELETE FROM summary_calls WHERE created_at < ?", (cutoff_epoch,)
            ).rowcount
            n += self._conn.execute(
                "DELETE FROM summary_failures WHERE resolved = 1 AND ts < ?", (cutoff_epoch,)
            ).rowcount
            self._conn.commit()
        return n

    # -- finished per-level summaries -------------------------------------

    def put_document_summary(
        self, doc_id: str, level: str, name: str, summary: str, *, prompt_version: str = "",
        model: str = "", chunk_count: int = 0, page_start: int = 0, page_end: int = 0,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO document_summaries (doc_id, level, name, summary, "
                "prompt_version, model, chunk_count, page_start, page_end, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (doc_id, level, name, summary, prompt_version, model, chunk_count,
                 page_start, page_end, time.time()),
            )
            self._conn.commit()

    def list_document_summaries(self, doc_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT level, name, summary, prompt_version, model, chunk_count, page_start, "
                "page_end, created_at FROM document_summaries WHERE doc_id = ? ORDER BY page_start, name",
                (doc_id,),
            ).fetchall()
        keys = ("level", "name", "summary", "prompt_version", "model", "chunk_count",
                "page_start", "page_end", "created_at")
        return [dict(zip(keys, r)) for r in rows]

    def delete_document(self, doc_id: str) -> None:
        """Forget everything derived from one document: its finished summaries,
        its per-call outputs and its dead-letter rows (which hold the FULL
        prompt, i.e. the document's own text). Called when the document is
        deleted - a deleted document's content must not outlive it in a cache,
        nor be routed to by a later "summarize this" question."""
        if not doc_id:
            return
        with self._lock:
            keys = [r[0] for r in self._conn.execute(
                "SELECT key FROM summary_calls WHERE doc_id = ?", (doc_id,)
            ).fetchall()]
            self._conn.execute("DELETE FROM summary_calls WHERE doc_id = ?", (doc_id,))
            self._conn.execute("DELETE FROM document_summaries WHERE doc_id = ?", (doc_id,))
            self._conn.execute("DELETE FROM summary_failures WHERE doc_id = ?", (doc_id,))
            self._conn.commit()
        for key in keys:
            redis_client.safely(lambda r, k=key: r.delete(self._redis_key(k)))

    # -- dead-letter queue -------------------------------------------------

    def add_failure(
        self, *, doc_id: str, level: str, system: str, user: str, max_tokens: int, error: str,
    ) -> int:
        """Queue a failed call. The same prompt failing again bumps `attempts`
        instead of adding a duplicate row."""
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM summary_failures WHERE resolved = 0 AND doc_id = ? "
                "AND system = ? AND user = ? AND max_tokens = ?",
                (doc_id, system, user, max_tokens),
            ).fetchone()
            if row:
                self._conn.execute(
                    "UPDATE summary_failures SET attempts = attempts + 1, error = ?, ts = ? WHERE id = ?",
                    (_scrub_error(error)[:500], time.time(), row[0]),
                )
                self._conn.commit()
                return row[0]
            cur = self._conn.execute(
                "INSERT INTO summary_failures (ts, doc_id, level, system, user, max_tokens, error) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (time.time(), doc_id, level, system, user, max_tokens, _scrub_error(error)[:500]),
            )
            self._conn.commit()
            return cur.lastrowid

    def list_failures(self, doc_id: Optional[str] = None, include_resolved: bool = False) -> list[dict]:
        clauses, params = [], []
        if not include_resolved:
            clauses.append("resolved = 0")
        if doc_id:
            clauses.append("doc_id = ?")
            params.append(doc_id)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, ts, doc_id, level, system, user, max_tokens, error, attempts, resolved "
                f"FROM summary_failures {where} ORDER BY id",
                params,
            ).fetchall()
        keys = ("id", "ts", "doc_id", "level", "system", "user", "max_tokens", "error", "attempts", "resolved")
        return [dict(zip(keys, r)) for r in rows]

    def resolve_failure(self, failure_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE summary_failures SET resolved = 1 WHERE id = ?", (failure_id,))
            self._conn.commit()

    def note_retry_failed(self, failure_id: int, error: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE summary_failures SET attempts = attempts + 1, error = ?, ts = ? WHERE id = ?",
                (error[:500], time.time(), failure_id),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


_caches: dict[str, SummaryCache] = {}
_caches_lock = threading.Lock()


def get_summary_cache(path: str | Path) -> SummaryCache:
    """One open connection per database file, shared by every summarizer."""
    key = str(Path(path).resolve())
    with _caches_lock:
        if key not in _caches:
            _caches[key] = SummaryCache(key)
        return _caches[key]


def purge_cache_older_than(path: str | Path, cutoff_epoch: float) -> int:
    """`SummaryCache.purge_older_than` for the retention scheduler. Does nothing
    (and creates nothing) when the cache database does not exist yet."""
    key = str(Path(path).resolve())
    if key not in _caches and not Path(key).exists():
        return 0
    return get_summary_cache(key).purge_older_than(cutoff_epoch)


def purge_document_summaries(path: str | Path, doc_id: str) -> None:
    """Best-effort `SummaryCache.delete_document` for the delete endpoints.

    Does nothing when the cache database does not exist yet - opening it would
    CREATE it, and a delete must not leave a new file behind. Never raises:
    a failed purge is logged, it must not turn a successful delete into a 500.
    """
    try:
        key = str(Path(path).resolve())
        if key not in _caches and not Path(key).exists():
            return
        get_summary_cache(key).delete_document(doc_id)
    except Exception:  # noqa: BLE001
        logger.warning("Could not purge cached summaries of document %s.", doc_id, exc_info=True)


_failures_lock = threading.Lock()


def _scrub_error(text: str) -> str:
    from app.services.ingestion.limits import scrub_known_secrets
    return scrub_known_secrets(text or "")


def record_failure(path: str | Path, *, error: str, section_sha: str, chars: int) -> None:
    """Append a failed section to the dead-letter file so it can be retried later.

    One JSON object per line. Rerunning the summary retries these sections: every
    section that succeeded is a cache hit, so only the failed ones call the model.
    """
    import json

    entry = {
        "ts": time.time(),
        "error": _scrub_error(error)[:500],
        "section_sha": section_sha,
        "chars": chars,
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with _failures_lock, target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
