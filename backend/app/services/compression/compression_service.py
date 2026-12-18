"""

Evidence compression: shrink what reaches the model, after retrieval has

already decided WHAT reaches it.


Position in the pipeline is the whole correctness argument, so it is stated

here rather than left to a config comment:


    retrieve -> fuse -> rerank -> expand -> dedup -> evidence select

      -> COMPRESS -> pack -> LLM


Compression runs on the final, ranked, deduplicated evidence set — never on a

corpus, never on a whole document, and never as a way of avoiding retrieval. A

compressor handed a 1M-character document is being used as a bad retriever; the

only thing it is allowed to see here is the handful of items retrieval already

chose.


Two implementations behind one Protocol:


  HeadroomCompressor      Headroom (`headroom-ai`), the context-optimization

                          layer the platform was asked to use. OPTIONAL: it

                          pulls ~21 packages and wants pydantic >= 2.13, while

                          this project pins pydantic 2.9.2 — so it is never

                          imported unless an operator has installed it and

                          turned it on, and the service degrades to the

                          built-in compressor when it is absent.

  ExtractiveCompressor    Built-in, zero new dependencies, deterministic. Keeps

                          the sentences that carry the query's terms and the

                          numbers/entities an answer gets cited against, drops

                          the connective filler between them.


Both obey the same two invariants, which are what make compression safe to put

in front of a grounded, citation-verified generator:


  1. **Never drop an evidence ITEM.** Compression shortens an item's text; it

     never removes one. Removing items is retrieval's and diversity's job, and

     an evidence_id that vanished after the answer plan was built would break

     citation alignment.

  2. **Never touch a table, a figure description, or a short item.** A table's

     value is in its structure, a figure description is already a compression

     of something else, and an item under the floor has nothing to gain. These

     pass through byte-for-byte.


Off by default. It is a quality/latency trade that has to be measured on a real

corpus before it is trusted, and the honest state of that measurement is in

docs/design/RETRIEVAL_UPGRADE.md.

"""

from __future__ import annotations


import re

import time

from dataclasses import dataclass, field

from typing import Optional, Protocol


from app.core.config import get_settings

from app.core.logger import get_logger

from app.core.tokens import count_tokens

from app.models.schemas import EvidenceItem, NodeType


logger = get_logger(__name__)


@dataclass

class CompressionStats:

    """What compression actually achieved. Reported on the generation span: a

    compression ratio without the token counts that produced it cannot be

    audited, and a ratio without `items_skipped` hides that most of the set may

    have been passed through untouched."""


    provider: str = "none"

    items_in: int = 0

    items_compressed: int = 0

    items_skipped: int = 0

    tokens_before: int = 0

    tokens_after: int = 0

    latency_ms: float = 0.0

    fallbacks: list[str] = field(default_factory=list)


    @property

    def ratio(self) -> float:

        """Fraction of tokens REMOVED. 0.0 means nothing was saved."""

        if self.tokens_before <= 0:

            return 0.0

        return max(0.0, 1.0 - (self.tokens_after / self.tokens_before))


    def as_dict(self) -> dict:

        return {

            "provider": self.provider,

            "items_in": self.items_in,

            "items_compressed": self.items_compressed,

            "items_skipped": self.items_skipped,

            "tokens_before": self.tokens_before,

            "tokens_after": self.tokens_after,

            "tokens_saved": max(0, self.tokens_before - self.tokens_after),

            "ratio": round(self.ratio, 4),

            "latency_ms": round(self.latency_ms, 2),

            "fallbacks": list(self.fallbacks),

        }


class Compressor(Protocol):

    name: str


    def compress(self, query: str, text: str, target_tokens: int) -> str: ...


# ── Built-in extractive compressor ──────────────────────────────────────────


#: Inserted where compression removed material between two kept spans, so the

#: output never implies that two non-adjacent passages were contiguous. Short on

#: purpose: it costs ~2 tokens and appears once per gap.

ELISION_MARKER = "[...]"


_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])|\n{2,}")

_NUMBER = re.compile(r"\d")

_TOKEN = re.compile(r"[a-z0-9]+")

_STOP = frozenset("""

a an the and or but if then than that this these those of in on at to for from by with

as is are was were be been being it its they them their there here which who whom whose

what when where why how not no nor do does did done can could will would should may might

""".split())


#: A capitalised token that is not sentence-initial: a name, a product, a

#: standard, an acronym. Sentence-initial words are excluded because every

#: sentence has one and it carries no signal.

_PROPER_NOUN = re.compile(r"(?<!^)(?<![.!?]\s)\b[A-Z][A-Za-z0-9-]+\b")


def _proper_noun_count(sentence: str) -> int:

    return len(_PROPER_NOUN.findall(sentence.strip()))


def _content_terms(text: str) -> frozenset[str]:

    return frozenset(

        t for t in _TOKEN.findall((text or "").lower()) if t not in _STOP and len(t) > 2

    )


class ExtractiveCompressor:

    """Keep the sentences that answer the question; drop the connective prose.


    Extractive, not abstractive, and that is deliberate: this text is about to

    be cited, claim-verified and quoted back to a user. An abstractive

    compressor would paraphrase, and a paraphrase cannot be checked against the

    source — it would turn the citation pipeline's job from "is this claim

    supported by the evidence" into "is this claim supported by a summary of the

    evidence", which is exactly the indirection grounded RAG exists to remove.

    Every sentence this returns is a verbatim span of the original.


    Scoring is deterministic (query-term overlap, plus a bonus for numerals and

    for the opening sentence, which usually carries the topic), so the same

    evidence compresses the same way every time and a regression test can

    assert on it.

    """


    name = "extractive"


    def compress(self, query: str, text: str, target_tokens: int) -> str:

        sentences = [s.strip() for s in _SENTENCE.split(text or "") if s.strip()]

        if len(sentences) <= 1:

            return text


        query_terms = _content_terms(query)

        scored: list[tuple[float, int, str]] = []

        for index, sentence in enumerate(sentences):

            terms = _content_terms(sentence)

            overlap = len(terms & query_terms) / (len(query_terms) or 1)

            score = overlap

            if _NUMBER.search(sentence):

                # Numerals are what a grounded answer is most often asked to

                # quote, and they are the hardest thing to recover once dropped.

                score += 0.25

            # Proper nouns and other capitalised mid-sentence tokens are the

            # other thing an answer gets cited against — a named system, person,

            # place or standard. Without this, a sentence that matches none of

            # the query's terms scores 0 whether it names MYCIN or is pure

            # filler, and the tiebreak (document order) then keeps whichever

            # filler happens to sit next to the best hit. That was measured:

            # the compressor dropped two of three facts in favour of padding.

            score += 0.15 * min(2, _proper_noun_count(sentence))

            if index == 0:

                score += 0.20

            scored.append((score, index, sentence))


        # Greedy by relevance, then restored to document order so the kept text

        # still reads as prose rather than as a ranked list of fragments.

        kept: list[tuple[int, str]] = []

        seen: set[str] = set()

        used = 0

        for score, index, sentence in sorted(scored, key=lambda s: (-s[0], s[1])):

            # Boilerplate repeats verbatim in real documents (headers, footers,

            # standing disclaimers). Keeping the same sentence twice spends

            # budget on zero additional information.

            key = " ".join(sentence.lower().split())

            if key in seen:

                continue

            cost = count_tokens(sentence)

            if kept and used + cost > target_tokens:

                continue

            seen.add(key)

            kept.append((index, sentence))

            used += cost

        kept.sort()

        return self._join(kept)


    @staticmethod

    def _join(kept: list[tuple[int, str]]) -> str:

        """Reassemble kept spans, marking where material was removed.


        Joining with a plain space was wrong, and measurably so: two passages

        that were separated by other text in the source came back reading as one

        continuous statement. For a system whose whole job is grounded citation

        that is a fidelity bug — a model (or a human auditing a quote) would

        infer an adjacency, and so a relationship, that the document does not

        assert.


        So spans are joined on the blank line that separated them in the source,

        and a gap gets an explicit ELISION marker. The marker costs about two

        tokens per gap and buys two things: the output no longer implies false

        adjacency, and every kept span remains an exact substring of the

        original, which makes the verbatim property testable rather than merely

        claimed.

        """

        if not kept:

            return ""

        parts: list[str] = []

        previous_index: Optional[int] = None

        for index, sentence in kept:

            if previous_index is not None and index != previous_index + 1:

                parts.append(ELISION_MARKER)

            parts.append(sentence)

            previous_index = index

        return "\n\n".join(parts)


# ── Headroom adapter ────────────────────────────────────────────────────────


class HeadroomCompressor:

    """Adapter over Headroom (`headroom-ai`), the context-optimization layer.


    Verified against headroom-ai 0.39.1 rather than written from the docs:


        compress(messages, model="...", model_limit=N, config=CompressConfig)

            -> CompressResult(messages, tokens_before, tokens_after,

                              compression_ratio, transforms_applied)


    Two gates have to be opened explicitly or this is silently a no-op, which is

    how it first measured here:

      * `compress_user_messages` defaults to **False**, and retrieved evidence

        travels in a user message.

      * `protect_recent` defaults to **4**, which protects every message in a

        short RAG prompt.


    MEASURED LIMITATION, stated here because it decides whether installing this

    is worth 21 packages. Headroom routes by content TYPE, and on

    headroom-ai 0.39.1 plain prose has no compressor — it returns

    `transforms_applied=['router:noop']` and 0 tokens saved. Measured on this

    platform's own content shapes:


        prose (user or tool message)   ratio 0.000   router:noop

        JSON array of retrieval hits   ratio 0.308   router:mixed

        log lines                      ratio 0.984   router:log

        Python source                  ratio 0.000   router:noop (needs the

                                                     `code` extra)


    So it earns its keep on a corpus of tool outputs, API payloads, logs or

    config, and does nothing for a corpus of PDF prose. This adapter exists and

    is correct; whether to enable it is a function of what a deployment actually

    indexes. See docs/design/RETRIEVAL_UPGRADE.md.


    Entry point resolution is by introspection, not a hardcoded path, so a

    version that moves `compress()` onto a client object still works. If nothing

    usable is found the constructor raises and `CompressionService` falls back to

    the built-in compressor with the reason recorded — a missing or changed

    optional dependency must never fail a request.

    """


    name = "headroom"


    def __init__(self, model: str = "", settings=None):

        self.settings = settings or get_settings()

        self.model = model or getattr(self.settings, "llm_model", "") or "gpt-4o"

        self._config = self._build_config()

        self._compress_fn = self._resolve()

        # Recorded from the last call so the service can report WHY Headroom

        # saved nothing (router:noop is a content-type verdict, not a failure).

        self.last_transforms: list[str] = []


    @staticmethod

    def available() -> bool:

        import importlib.util


        return importlib.util.find_spec("headroom") is not None


    def _model_limit(self) -> int:

        """Headroom wants the model's context window. Take the one this platform

        already resolves rather than its 200k default, which would otherwise

        tell Headroom there is 24x more room than the endpoint actually has."""

        try:

            from app.core.model_context import resolve_context_window


            return int(resolve_context_window(self.settings).total_tokens)

        except Exception:  # noqa: BLE001

            return int(getattr(self.settings, "llm_context_tokens", 8192) or 8192)


    def _build_config(self):

        from headroom import CompressConfig


        return CompressConfig(

            # Retrieved evidence is in a user message, and every message in a

            # RAG prompt is "recent" — both defaults have to be overridden or

            # nothing is ever compressed.

            compress_user_messages=True,

            protect_recent=0,

            min_tokens_to_compress=int(

                getattr(self.settings, "compression_min_item_tokens", 120)

            ),

        )


    def _resolve(self):

        import headroom


        limit = self._model_limit()

        fn = getattr(headroom, "compress", None)

        if callable(fn):

            return lambda messages: fn(

                messages, model=self.model, model_limit=limit, config=self._config

            )


        for attribute in ("HeadroomClient", "Headroom"):

            client_class = getattr(headroom, attribute, None)

            if client_class is None:

                continue

            method = getattr(client_class, "compress", None)

            if callable(method):

                client = client_class()

                return lambda messages: client.compress(

                    messages, model=self.model, model_limit=limit, config=self._config

                )


        raise RuntimeError(

            "headroom is installed but exposes no compress() entry point; "

            f"available names: {sorted(n for n in dir(headroom) if not n.startswith('_'))[:20]}"

        )


    def compress(self, query: str, text: str, target_tokens: int) -> str:

        # The query leads as its own message so Headroom's router can see what

        # the content is being compressed FOR. It is also the one message worth

        # protecting, but `protect_recent` counts from the END, so protecting it

        # would protect the evidence instead — hence 0, and the query's own

        # handful of tokens are simply re-sent.

        messages = [

            {"role": "user", "content": query},

            {"role": "user", "content": text},

        ]

        result = self._compress_fn(messages)

        self.last_transforms = list(getattr(result, "transforms_applied", []) or [])

        compressed = self._extract_last_content(result)

        if not compressed:

            raise RuntimeError("headroom returned no usable compressed content")

        return compressed


    @staticmethod

    def _extract_last_content(result) -> str:

        """Pull the compressed evidence message back out of Headroom's result.


        Tolerant by design: the result is variously a list of messages, an

        object with `.messages`, or a dict wrapping one, and the adapter should

        not fail on a shape change it can navigate.

        """

        messages = result

        for attribute in ("messages", "compressed_messages"):

            if hasattr(result, attribute):

                messages = getattr(result, attribute)

                break

        else:

            if isinstance(result, dict):

                messages = result.get("messages") or result.get("compressed_messages") or result

        if isinstance(messages, str):

            return messages

        if not isinstance(messages, (list, tuple)) or not messages:

            return ""

        last = messages[-1]

        if isinstance(last, dict):

            content = last.get("content", "")

        else:

            content = getattr(last, "content", "")

        if isinstance(content, list):

            # OpenAI-style content parts.

            content = " ".join(

                part.get("text", "") for part in content

                if isinstance(part, dict) and part.get("type") == "text"

            )

        return content if isinstance(content, str) else ""


# ── The service ─────────────────────────────────────────────────────────────


class CompressionService:

    def __init__(self, settings=None, compressor: Optional[Compressor] = None):

        self.settings = settings or get_settings()

        self._compressor = compressor

        self._init_fallbacks: list[str] = []


    @property

    def enabled(self) -> bool:

        return bool(getattr(self.settings, "evidence_compression_enabled", False))


    @property

    def compressor(self) -> Compressor:

        if self._compressor is None:

            self._compressor = self._build()

        return self._compressor


    def _build(self) -> Compressor:

        provider = (getattr(self.settings, "compression_provider", "extractive") or "").lower()

        if provider == "headroom":

            if not HeadroomCompressor.available():

                self._init_fallbacks.append("headroom_not_installed")

                logger.warning(

                    "COMPRESSION_PROVIDER=headroom but the 'headroom-ai' package is not "

                    "installed (pip install -r requirements/compression.txt); using the "

                    "built-in extractive compressor instead."

                )

            else:

                try:

                    return HeadroomCompressor(settings=self.settings)

                except Exception:  # noqa: BLE001 — an optional dep must not fail requests

                    self._init_fallbacks.append("headroom_init_failed")

                    logger.warning(

                        "Headroom is installed but could not be initialised; using the "

                        "built-in extractive compressor instead.", exc_info=True,

                    )

        return ExtractiveCompressor()


    # -- Public API --------------------------------------------------------


    def compress_evidence(

        self, query: str, evidence: list[EvidenceItem],

        token_budget: Optional[int] = None,

    ) -> tuple[list[EvidenceItem], CompressionStats]:

        """Shorten each eligible evidence item's text in place-by-copy.


        Returns a NEW list of the SAME length and order — see invariant 1 in the

        module docstring. `token_budget`, when given, is the total token budget

        for the whole set and is divided across the eligible items; without it

        each item is compressed to `compression_target_tokens`.

        """

        stats = CompressionStats(items_in=len(evidence))

        if not evidence or not self.enabled:

            return evidence, stats


        started = time.perf_counter()

        compressor = self.compressor

        stats.provider = compressor.name

        stats.fallbacks.extend(self._init_fallbacks)


        floor = int(getattr(self.settings, "compression_min_item_tokens", 120))

        default_target = int(getattr(self.settings, "compression_target_tokens", 180))


        eligible = [i for i, item in enumerate(evidence) if self._is_eligible(item, floor)]

        if token_budget and eligible:

            # Share the budget evenly rather than proportionally to current

            # length: a long item is not more entitled to context than a short

            # one, and proportional sharing would let one verbose source keep

            # the slack that compression was meant to reclaim.

            per_item = max(floor // 2, token_budget // len(eligible))

        else:

            per_item = default_target


        out: list[EvidenceItem] = []

        eligible_set = set(eligible)

        for index, item in enumerate(evidence):

            before = count_tokens(item.content or "")

            stats.tokens_before += before

            if index not in eligible_set:

                stats.items_skipped += 1

                stats.tokens_after += before

                out.append(item)

                continue

            compressed = self._compress_one(query, item.content, per_item, stats)

            after = count_tokens(compressed)

            # A "compression" that grew the text, or emptied it, is a failure of

            # the compressor and not a result worth keeping.

            if not compressed.strip() or after >= before:

                stats.items_skipped += 1

                stats.tokens_after += before

                out.append(item)

                continue

            stats.items_compressed += 1

            stats.tokens_after += after

            out.append(item.model_copy(update={

                "content": compressed,

                "compressed": True,

                "original_token_count": before,

            }))


        stats.latency_ms = (time.perf_counter() - started) * 1000.0

        if stats.items_compressed:

            logger.info(

                "Compression[%s]: %d/%d item(s), %d -> %d tokens (%.1f%% saved) in %.0fms.",

                stats.provider, stats.items_compressed, stats.items_in,

                stats.tokens_before, stats.tokens_after, stats.ratio * 100, stats.latency_ms,

            )

        return out, stats


    def _is_eligible(self, item: EvidenceItem, floor: int) -> bool:

        """Which items may be compressed at all — invariant 2."""

        if item.node_type in (NodeType.TABLE, NodeType.IMAGE):

            return False

        if item.table_markdown:

            return False

        return count_tokens(item.content or "") > floor


    def _compress_one(

        self, query: str, text: str, target_tokens: int, stats: CompressionStats,

    ) -> str:

        try:

            return self.compressor.compress(query, text, target_tokens)

        except Exception:  # noqa: BLE001 — never fail a request over compression

            if "compress_error" not in stats.fallbacks:

                stats.fallbacks.append("compress_error")

            logger.warning("Compression failed for one item; keeping it uncompressed.", exc_info=True)

            return text




