"""
Whole-document summarization via map-reduce.

Similarity retrieval (top-k) is the wrong tool for "summarize the document" — it
returns a few chunks similar to the literal query, never the whole document. This
service instead takes ALL chunks of a document and summarizes them:

  map    : group consecutive chunks into batches that fit one LLM call, and
           summarize each batch into bullet points.
  reduce : combine the section summaries into one coherent document summary.

For documents small enough to fit a single batch, the map output IS the summary
(no reduce needed). The MCP quality gate is intentionally bypassed for summaries
— its precision/faithfulness metrics assume a question-answering task, not a
"summarize everything" task.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

import hashlib
from app.core.config import get_settings
from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.token_budget import OverBudgetError, TokenBudget, tail_by_tokens
from app.core.tokens import count_tokens
from app.services import cancellation
from app.services.summarization.summary_cache import (
    cache_key, get_summary_cache,
)
from app.core.prompts import (
    SUMMARIZE_CARRY_TEMPLATE,
    SUMMARIZE_PROMPT_VERSION,
    SUMMARIZE_MAP_TEMPLATE,
    SUMMARIZE_REDUCE_TEMPLATE,
    SUMMARIZE_SYSTEM_PROMPT,
)
from app.models.schemas import Chunk, NodeType

logger = get_logger(__name__)

# (system, user, max_tokens) -> completion
CompleteFn = Callable[[str, str, int], str]

EMPTY_MESSAGE = "There is no indexed content to summarize for this document."

#: Tokens of the previous batch's raw tail carried into the next map prompt.
CARRY_TOKENS = 50
#: Fixed per-prompt cost of the carry header, so the input budget stays honest.
CARRY_FRAMING_TOKENS = 40
FAILURE_NOTICE = "section(s) could not be summarized"


def _node_text(chunk: Chunk) -> str:
    """What the summarizer should read for one node, labelled by modality so a
    table or figure is summarized as such rather than as stray prose."""
    body = chunk.display_text
    if chunk.node_type == NodeType.TEXT:
        return body
    # A caption almost always already names the thing ("Table 1: Revenue"), so
    # prefixing the kind would stutter; fall back to the bare kind when the
    # source printed no caption.
    label = chunk.caption or ("Table" if chunk.node_type == NodeType.TABLE else "Figure")
    return f"[{label}]\n{body}"


class SummarizationService:
    def __init__(
        self, settings=None, complete_fn: Optional[CompleteFn] = None,
        budget: Optional[TokenBudget] = None,
    ):
        self.settings = settings or get_settings()
        self._complete = complete_fn or self._llm_complete
        # An injected completion function means no real endpoint, so do not
        # probe one for its window: use the configured number directly.
        self._budget = budget
        if self._budget is None and complete_fn is not None:
            self._budget = TokenBudget(
                window=int(getattr(self.settings, "llm_context_tokens", 8192) or 8192),
                safety_margin=int(getattr(self.settings, "llm_safety_margin_tokens", 800)),
            )
        # Set per-call by summarize(); None means progress reporting is off.
        # NB: this makes a single service instance non-reentrant for concurrent
        # summarize() calls, which matches how the endpoint uses it (one document
        # at a time) — two overlapping calls would only cross-report progress,
        # never corrupt a summary.
        self._job_id: Optional[str] = None
        self._doc_id = ""
        self._doc_chunk_count = 0
        self._failed_items = 0
        self._fail_lock = threading.Lock()

    def summarize(self, chunks: list[Chunk], job_id: Optional[str] = None) -> str:
        """Summarize a whole document (flat map-reduce). A section that could not
        be summarized is never dropped silently: the result says so."""
        self._begin_run(chunks, job_id)
        result = self._with_failure_notice(self._summarize(chunks, job_id, self._words("book")))
        self._persist("book", "", result, chunks)
        return result

    def _begin_run(self, chunks: list[Chunk], job_id: Optional[str] = None) -> None:
        self._job_id = job_id
        self._failed_items = 0
        self._doc_id = getattr(chunks[0], "document_id", "") if chunks else ""
        # Staleness guard recorded with every persisted summary. A run over a
        # whole document is detected by all its chunks sharing the document id.
        self._doc_chunk_count = len(chunks)

    def _with_failure_notice(self, summary: str) -> str:
        if self._failed_items and FAILURE_NOTICE not in summary:
            return (
                f"{summary}\n\n> **Incomplete:** {self._failed_items} {FAILURE_NOTICE} and "
                "are missing above. Run `retry-failed`, then summarize again (finished work is cached)."
            )
        return summary

    def _persist(self, level: str, name: str, text: str, chunks: list[Chunk]) -> None:
        """Save a FINISHED summary so it can be served without recomputation.

        Skipped when anything in the run failed (an incomplete summary must not
        become the authoritative answer), when it is the empty/placeholder
        message, or when the chunks span several documents (a collection-wide
        summary has no single owner)."""
        if not text or text == EMPTY_MESSAGE or self._failed_items or not chunks:
            return
        doc_ids = {getattr(c, "document_id", "") for c in chunks}
        if len(doc_ids) != 1 or not next(iter(doc_ids)):
            return
        try:
            pages = [c.page_number for c in chunks]
            get_summary_cache(self.settings.summary_cache_path).put_document_summary(
                next(iter(doc_ids)), level, name, text,
                prompt_version=SUMMARIZE_PROMPT_VERSION,
                model=getattr(self.settings, "llm_model", ""),
                chunk_count=self._doc_chunk_count or len(chunks),
                page_start=min(pages), page_end=max(pages),
            )
        except Exception:  # noqa: BLE001 — persistence is an optimization
            logger.warning("Could not persist the %s summary.", level, exc_info=True)

    def _record_failure(self, level: str, system: str, user: str, max_tokens: int, exc: Exception) -> None:
        with self._fail_lock:
            self._failed_items += 1
        if getattr(self, "_job_id", None):
            from app.services.progress import get_progress_tracker

            get_progress_tracker().record_failure(self._job_id)
        try:
            get_summary_cache(self.settings.summary_cache_path).add_failure(
                doc_id=self._doc_id, level=level, system=system, user=user,
                max_tokens=max_tokens, error=f"{type(exc).__name__}: {exc}",
            )
        except Exception:  # noqa: BLE001 — never let bookkeeping mask the original failure
            logger.warning("Could not write to the summary dead-letter table.", exc_info=True)

    def _summarize(
        self, chunks: list[Chunk], job_id: Optional[str], final_words: int,
    ) -> str:
        """Summarize a whole document.

        `job_id` opts into live progress reporting. This matters here more than
        anywhere else in the platform: a 428-page book becomes ~129 LLM calls at
        ~13s each, so without progress the request looks hung for minutes.
        """
        self._job_id = job_id
        if not chunks:
            return EMPTY_MESSAGE

        # Reading order, not just page order: a page can carry text, a table and
        # a figure interleaved, and `node_index` is what puts them back in the
        # order a person reads them. (Pre-multimodal rows all report 0, which
        # leaves them in their existing page order.)
        ordered = sorted(chunks, key=lambda c: (c.page_number, c.node_index))
        batches = self._batch(ordered, self.settings.summarize_batch_chars)
        # `display_text` so a table contributes its clean markdown instead of the
        # search-tuned blob, and a figure contributes its description.
        texts = ["\n\n".join(_node_text(c) for c in b) for b in batches]
        # The char budget is only a proxy; the token budget is the hard limit.
        texts = self._fit_texts(texts, self._map_input_tokens())
        # Continuity: each batch after the first sees the raw tail of the one
        # before it. Raw text (not the previous summary) so the map stays parallel.
        items = [
            (t, texts[i - 1] if i else "") for i, t in enumerate(texts)
        ]
        logger.info("Summarizing %d chunks in %d batch(es).", len(ordered), len(texts))

        # Single batch: one call, no need for a pool or a reduce step.
        if len(texts) == 1:
            cancellation.raise_if_cancelled(job_id)
            self._progress_stage("summarizing", total=1, detail="1 section")
            # No explicit advance here: _safe_section already counts itself in
            # its `finally`, and doing both reported 2/1.
            return self._safe_section((texts[0], "", final_words)) or EMPTY_MESSAGE

        # Map: section summaries are independent -> run concurrently. ex.map
        # preserves input order, so partials stay in page order.
        self._progress_stage(
            "summarizing sections", total=len(texts),
            detail=f"{len(texts)} section(s) of {len(ordered)} nodes",
        )
        map_items = [(t, prev, self._words("map")) for t, prev in items]
        partials = [p for p in self._run_parallel(self._safe_section, map_items, job_id) if p]
        if not partials:
            return EMPTY_MESSAGE
        if len(partials) == 1:
            return partials[0]
        result = self._reduce_tree(partials, job_id, final_words)
        self._log_budget_stats()
        return result

    def summarize_hierarchical(self, chunks: list[Chunk], job_id: Optional[str] = None) -> str:
        self._begin_run(chunks, job_id)
        result = self._with_failure_notice(self._hierarchical(chunks, job_id))
        self._persist("book", "", result, chunks)
        return result

    def _hierarchical(self, chunks: list[Chunk], job_id: Optional[str] = None) -> str:
        """Summarize a whole book by its top-level parts, then combine the parts.

        Level 1 is the per-section work inside each part; each part's summary is
        a Level-2 node; the book summary combines the part summaries. Parts come
        from the parser's heading path (the first segment of section_path), so a
        document with no headings is one part and falls back to a flat summary.

        Every part summary is an ordinary cached LLM call, so a stopped run resumes
        at the part it was on, and re-summarizing one changed part leaves the others
        untouched.
        """
        parts = self._group_by_part(chunks)
        if len(parts) <= 1:
            return self.summarize(chunks, job_id=job_id)

        self._progress_stage(
            "summarizing parts", total=len(parts), detail=f"{len(parts)} part(s)",
        )
        part_summaries: list[str] = []
        for name, part_chunks in parts:
            cancellation.raise_if_cancelled(job_id)
            failed_before = self._failed_items
            text = self._summarize(part_chunks, job_id, self._words("part")) or EMPTY_MESSAGE
            if self._failed_items == failed_before:  # never persist an incomplete part
                self._persist("part", name, text, part_chunks)
            part_summaries.append(f"## {name}\n{text}")
            self._progress_advance()
        if not any(s for s in part_summaries):
            return EMPTY_MESSAGE
        self._progress_stage("combining parts", total=max(1, len(part_summaries) - 1))
        result = self._reduce_tree(part_summaries, job_id, self._words("book"))
        self._log_budget_stats()
        return result

    # -- token budgeting --------------------------------------------------

    def _get_budget(self) -> TokenBudget:
        if self._budget is None:
            self._budget = TokenBudget.from_settings(self.settings)
        return self._budget

    def _words(self, level: str) -> int:
        """Hard length limit (words) per summary level: map ~120, part ~250,
        book ~500. Written into the prompt, so it also bounds output tokens."""
        defaults = {"map": 120, "part": 250, "book": 500}
        return int(getattr(self.settings, f"summarize_{level}_words", defaults[level]))

    def _map_input_tokens(self) -> int:
        """Tokens of section text one map call can carry (carry-over included)."""
        return self._get_budget().input_budget(
            SUMMARIZE_SYSTEM_PROMPT, self.settings.summarize_map_max_tokens,
            overhead=SUMMARIZE_MAP_TEMPLATE.format(text="", max_words=self._words("map"), carry=""),
        ) - CARRY_TOKENS - CARRY_FRAMING_TOKENS

    def _reduce_input_tokens(self) -> int:
        """Tokens of joined partial summaries one reduce call can carry."""
        return self._get_budget().input_budget(
            SUMMARIZE_SYSTEM_PROMPT, self.settings.summarize_reduce_max_tokens,
            overhead=SUMMARIZE_REDUCE_TEMPLATE.format(summaries="", max_words=self._words("book")),
        )

    def _fit_texts(self, texts: list[str], max_tokens: int) -> list[str]:
        """Split any text that exceeds the token budget (with overlap) so every
        returned text is guaranteed to fit one call."""
        out: list[str] = []
        for t in texts:
            if count_tokens(t) <= max_tokens:
                out.append(t)
            else:
                pieces = self._get_budget().split_by_tokens(t, max_tokens)
                logger.warning(
                    "Batch of %d tokens exceeds the %d-token input budget; split into %d piece(s).",
                    count_tokens(t), max_tokens, len(pieces),
                )
                out.extend(pieces)
        return out

    def _log_budget_stats(self) -> None:
        if self._budget is not None:
            logger.info("Token budget stats: %s (window %d)", self._budget.stats.snapshot(), self._budget.window)

    @staticmethod
    def _group_by_part(chunks: list[Chunk]) -> list[tuple[str, list[Chunk]]]:
        """Consecutive chunks grouped by their top-level heading, in reading order."""
        ordered = sorted(chunks, key=lambda c: (c.page_number, c.node_index))
        parts: list[tuple[str, list[Chunk]]] = []
        for chunk in ordered:
            top = (chunk.section_path or "").split(" > ")[0].strip() or "Front matter"
            if parts and parts[-1][0] == top:
                parts[-1][1].append(chunk)
            else:
                parts.append((top, [chunk]))
        return parts

    # -- progress reporting (no-ops unless a job_id was supplied) ----------

    def _progress_stage(self, stage: str, total: int = 0, detail: str = "") -> None:
        if not getattr(self, "_job_id", None):
            return
        from app.services.progress import get_progress_tracker

        get_progress_tracker().stage(self._job_id, stage, total=total, detail=detail)

    def _record_call(self, **kw) -> None:
        if not getattr(self, "_job_id", None):
            return
        from app.services.progress import get_progress_tracker

        get_progress_tracker().record_call(self._job_id, **kw)

    def _progress_advance(self, by: int = 1) -> None:
        if not getattr(self, "_job_id", None):
            return
        from app.services.progress import get_progress_tracker

        get_progress_tracker().advance(self._job_id, by)

    # -- internals ---------------------------------------------------------

    def _run_parallel(self, fn, items: list, job_id: Optional[str] = None):
        """Run fn over items, concurrently when allowed. ThreadPool is fine
        because chat_completion is blocking I/O (a new httpx client per call).

        Each item checks for a stop request before it starts, so a cancelled job
        drains its queued sections immediately instead of making one more LLM
        call per remaining section. The check sits outside _safe_section's
        error handling on purpose: a stop must not be swallowed as a failed
        section.
        """
        def guarded(item):
            cancellation.raise_if_cancelled(job_id)
            return fn(item)

        workers = max(1, min(self.settings.summarize_max_concurrency, len(items)))
        if workers == 1:
            return [guarded(x) for x in items]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            return list(ex.map(guarded, items))

    def _safe_section(self, item) -> str:
        """Summarize one map item; on failure dead-letter it and return "" so one
        bad section (e.g. a dropped connection) doesn't sink the whole run. The
        failure is counted and the final summary says it is incomplete."""
        text, prev, words = item
        system, user, max_tokens = self._map_prompt(text, prev, words)
        try:
            return self._complete(system, user, max_tokens).strip()
        except Exception as exc:
            logger.exception("Section summary failed; dead-lettered.")
            self._record_failure("map", system, user, max_tokens, exc)
            return ""
        finally:
            # Counted whether or not the section succeeded — progress tracks work
            # attempted, so a failing section can't stall the bar at 90%.
            self._progress_advance()

    def _map_prompt(self, text: str, prev_text: str, words: int) -> tuple[str, str, int]:
        tail = tail_by_tokens(prev_text, CARRY_TOKENS)
        carry = SUMMARIZE_CARRY_TEMPLATE.format(tail=tail.strip()) if tail.strip() else ""
        user = SUMMARIZE_MAP_TEMPLATE.format(text=text, max_words=words, carry=carry)
        return SUMMARIZE_SYSTEM_PROMPT, user, self.settings.summarize_map_max_tokens

    @staticmethod
    def _batch(chunks: list[Chunk], budget: int) -> list[list[Chunk]]:
        """Greedily group consecutive chunks until adding the next would exceed
        the character budget. A single oversized chunk gets its own batch."""
        batches: list[list[Chunk]] = []
        current: list[Chunk] = []
        size = 0
        for c in chunks:
            clen = len(_node_text(c))
            if current and size + clen > budget:
                batches.append(current)
                current, size = [], 0
            current.append(c)
            size += clen
        if current:
            batches.append(current)
        return batches

    def _reduce_tree(
        self, partials: list[str], job_id: Optional[str] = None,
        final_words: Optional[int] = None,
    ) -> str:
        """Combine section summaries hierarchically: group them into batches that
        fit the char budget, combine each group, and repeat on the results until
        one summary remains. This prevents a single huge reduce request (which
        for a large document overflows the model's context window -> 400)."""
        budget = self.settings.summarize_batch_chars
        current = partials
        final_words = final_words or self._words("book")
        depth = 0
        while len(current) > 1:
            depth += 1
            groups = self._group_by_chars(current, budget)
            groups = self._fit_groups(groups)
            # If nothing combined (every item already exceeds the budget), force
            # fixed pairs so the tree still converges instead of looping.
            if len(groups) == len(current):
                groups = self._fit_groups([current[i:i + 2] for i in range(0, len(current), 2)])
            logger.info(
                "Reduce level %d: %d summaries -> %d group(s)", depth, len(current), len(groups)
            )
            # Named per level so the UI shows the tree collapsing (129 → 28 → 6 → 1)
            # instead of a second opaque wait after the map phase finishes.
            self._progress_stage(
                f"combining (level {depth})", total=len(groups),
                detail=f"{len(current)} summaries -> {len(groups)} group(s)",
            )
            # Intermediate levels use the part limit; only the last call is held
            # to the (larger) limit of the level being produced.
            words = final_words if len(groups) == 1 else self._words("part")
            combine_items = [(g, words) for g in groups]
            current = [c for c in self._run_parallel(self._safe_combine, combine_items, job_id) if c]
            if not current:
                return EMPTY_MESSAGE
            if depth > 30:  # safety valve against pathological non-convergence
                logger.warning("Reduce tree too deep; returning best-effort combine.")
                return self._safe_combine((current, final_words)) or current[0]
        return current[0]

    def _fit_groups(self, groups: list[list[str]]) -> list[list[str]]:
        """Re-pack any reduce group whose joined text would overflow the window.
        Per-section labels cost a few tokens each, so they are budgeted too."""
        limit = self._reduce_input_tokens()
        out: list[list[str]] = []
        for g in groups:
            joined = sum(count_tokens(x) + 6 for x in g)
            if joined <= limit:
                out.append(g)
            else:
                out.extend(self._get_budget().pack(g, limit - 6, joiner_tokens=6))
        return out

    def _safe_combine(self, item) -> str:
        group, words = item
        try:
            return self._combine_group(group, words)
        except Exception as exc:
            logger.exception("Reduce combine failed; dead-lettered, keeping the group's text.")
            joined = self._joined(group)
            self._record_failure(
                "reduce", SUMMARIZE_SYSTEM_PROMPT,
                SUMMARIZE_REDUCE_TEMPLATE.format(summaries=joined, max_words=words),
                self.settings.summarize_reduce_max_tokens, exc,
            )
            # Keep every summary in the group (the next level repacks them) rather
            # than silently discarding all but the first.
            return "\n\n".join(group)
        finally:
            self._progress_advance()

    @staticmethod
    def _joined(group: list[str]) -> str:
        return "\n\n".join(f"Section {i + 1}:\n{s}" for i, s in enumerate(group))

    def _combine_group(self, group: list[str], words: int) -> str:
        if len(group) == 1:
            return group[0]
        return self._complete(
            SUMMARIZE_SYSTEM_PROMPT,
            SUMMARIZE_REDUCE_TEMPLATE.format(summaries=self._joined(group), max_words=words),
            self.settings.summarize_reduce_max_tokens,
        ).strip()

    @staticmethod
    def _group_by_chars(items: list[str], budget: int) -> list[list[str]]:
        """Greedily group consecutive summaries up to the char budget (order
        preserved, so the document's narrative order survives the reduce tree)."""
        groups: list[list[str]] = []
        current: list[str] = []
        size = 0
        for it in items:
            ilen = len(it)
            if current and size + ilen > budget:
                groups.append(current)
                current, size = [], 0
            current.append(it)
            size += ilen
        if current:
            groups.append(current)
        return groups

    def _llm_complete(self, system: str, user: str, max_tokens: int) -> str:
        """One summarization call, served from the durable cache when possible.

        A cache hit costs nothing and skips the model entirely, which is what makes
        a killed run resumable and an unchanged document free to re-summarize.
        Empty output is never cached, so a transient empty reply is retried next run.
        """
        model = self.settings.llm_model
        key = cache_key(model, system, user, max_tokens)
        cache = get_summary_cache(self.settings.summary_cache_path)
        cached = cache.get(key)
        if cached is not None:
            self._record_call(cache_hit=True)
            # Counted in the platform-wide ledger too: "0 model calls" must be distinguishable from
            # "every section was served from the cache".
            from app.core.llm_ledger import get_ledger
            get_ledger().cache_hit("summarization")
            return cached
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        # Refuse an over-budget prompt instead of letting the endpoint 400 (or
        # worse, truncate): the batch was meant to be packed to fit.
        prompt_tokens = self._get_budget().guard(messages, max_tokens, label="summarize")
        started = time.monotonic()
        output = chat_completion(
            messages=messages,
            temperature=0.2,
            max_tokens=max_tokens,
        )
        self._record_call(
            tokens_in=prompt_tokens, tokens_out=count_tokens(output or ""),
            latency_s=time.monotonic() - started,
        )
        if output and output.strip():
            cache.put(
                key, model, output, prompt_version=SUMMARIZE_PROMPT_VERSION,
                level="map" if "Section:" in user else "reduce", doc_id=self._doc_id,
            )
        return output


    # -- dead-letter retry --------------------------------------------------

    def retry_failed(self, doc_id: Optional[str] = None) -> dict:
        """Re-run every unresolved dead-lettered call on its own. A success is
        cached under the same key the original call would have used, so the next
        summarize run picks it up for free. Returns counts."""
        cache = get_summary_cache(self.settings.summary_cache_path)
        done = failed = 0
        for row in cache.list_failures(doc_id):
            try:
                out = self._llm_complete(row["system"], row["user"], row["max_tokens"])
                if not (out or "").strip():
                    raise RuntimeError("empty completion")
                cache.resolve_failure(row["id"])
                done += 1
            except Exception as exc:  # noqa: BLE001
                cache.note_retry_failed(row["id"], f"{type(exc).__name__}: {exc}")
                failed += 1
        return {"retried": done + failed, "resolved": done, "still_failing": failed}


_summarization_service: Optional[SummarizationService] = None


def get_summarization_service() -> SummarizationService:
    global _summarization_service
    if _summarization_service is None:
        _summarization_service = SummarizationService()
    return _summarization_service
