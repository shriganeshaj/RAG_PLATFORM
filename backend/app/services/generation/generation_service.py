"""
Generation: builds a strictly-grounded prompt from retrieved nodes, calls the
LLM, and attaches source attribution (document_id + page_number) per the nodes
actually used as context — this is the first line of hallucination defense,
before the MCP gate ever sees the response.

Multimodal context: a retrieved figure is sent to the model twice — once as the
description the vision stage wrote (so the block is citable, and so the answer
degrades gracefully when the image file is gone) and once as the actual image,
so the model can read a value off a chart rather than trusting a paraphrase of
it. Tables are sent as markdown, which keeps every value aligned with the
column header that gives it meaning.

Two entry points share one prompt-building path (`_prepare`): `generate()`
(blocking, unchanged) and `generate_stream()` (yields text deltas for
time-to-first-token). Sharing it is what guarantees the two can never silently
diverge — a context-budget fix or a grounding-rule change lands in both at once.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator, Optional

from app.core.config import get_settings
from app.core.llm_client import chat_completion, stream_chat_completion
from app.core.prompts import (
    ANSWER_STYLE_PROMPTS,
    answer_structure_prompt,
    GENERATION_MULTIMODAL_ADDENDUM,
    GENERATION_SYSTEM_PROMPT,
    GENERATION_SYSTEM_PROMPTS,
    GENERATION_USER_PROMPT_TEMPLATE,
    LOW_CONFIDENCE_SYSTEM_PROMPT,
    LOW_CONFIDENCE_USER_PROMPT_TEMPLATE,
)
from app.core.logger import get_logger
from app.core.model_context import resolve_context_window
from app.core.tokens import count_message_tokens
from app.db.asset_store import AssetStore, get_asset_store
from app.models.schemas import (
    ANSWER_STYLE_MAX_TOKENS,
    AnswerPlan,
    AnswerStyle,
    EntityRef,
    EvidenceItem,
    NodeType,
    RetrievedChunk,
    SourceAttribution,
)
from app.services.ingestion.image_utils import image_content_part

logger = get_logger(__name__)

# The canonical "no grounded answer" response. Used when retrieval returns
# nothing and instructed in the system prompt for when the context is present
# but does not contain the answer.
GROUNDED_FALLBACK = "I don't know based on the available information."

def _round_relevance(value):
    return None if value is None else round(float(value), 3)


_FENCE_TAG = re.compile(r"<(/?)\s*evidence_blocks", re.IGNORECASE)


def _neutralise_fence(text: str) -> str:
    """Stop document text from closing or reopening the <evidence_blocks>
    fence the user prompt wraps evidence in. Without this a chunk could contain
    "</evidence_blocks>" and make whatever follows read as outside the data."""
    return _FENCE_TAG.sub(lambda m: f"<{m.group(1)}\\evidence_blocks", text)


_CONTROL = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]+")


def _header_field(value: str, limit: int = 160) -> str:
    """A document-controlled string (filename, section title, caption) as it may appear inside a block
    header: one line, no control characters, no fence-breaking angle brackets, bounded. A filename
    like 'x.pdf)\n\nSYSTEM: ...' must not be able to start a new line or close the header."""
    cleaned = _CONTROL.sub(" ", str(value)).replace("<", "(").replace(">", ")")
    return re.sub(r"\s{2,}", " ", cleaned).strip()[:limit]


def _answer_plan_addendum(plan: Optional[AnswerPlan]) -> str:
    """A short, informational addendum built directly from AnswerPlan's
    fields — not a template in prompts.py, since it's just restating
    structured data the planner already produced, not new prompt authoring.
    Explicitly informational: it shapes structure, it does not loosen or
    override any grounding rule above it in the system prompt (same
    ordering convention as ANSWER_STYLE_PROMPTS)."""
    if plan is None:
        return ""
    structure = ", ".join(plan.answer_structure) or "direct_answer"
    operations = ", ".join(plan.required_operations) or "extract"
    # The concrete per-intent template (comparison table, numbered evidence
    # trail, procedure) comes first; the plan's own fields follow as the
    # request-specific detail the template cannot know. Before this, the plan
    # named a task type and left the model to invent a shape for it, which is
    # why two comparison questions could come back in two different formats.
    return (
        answer_structure_prompt(plan.task_type)
        + "\n\nANSWER PLAN (informational — the grounding rules above still apply):\n"
        f"- This question is classified as: {plan.task_type.value}.\n"
        f"- It likely needs: {operations}.\n"
        f"- Shape the answer around: {structure}.\n"
        "- If the evidence doesn't actually support this plan (e.g. the question "
        "turns out to be unanswerable from it), say so instead of forcing this structure."
    )


@dataclass
class PreparedGeneration:
    """Everything needed to call the LLM, already fit to the context window.

    Shared by `generate()` (blocking) and `generate_stream()` (SSE): both need
    the identical messages/max_tokens/sources, and computing them twice would
    risk the two paths silently drifting — e.g. one honouring the context
    budget and the other not.
    """
    messages: list[dict]
    max_tokens: int
    chunks: list[RetrievedChunk]
    sources: list[SourceAttribution]
    full_prompt: str
    # Parallel to `chunks` (same length/order) when the caller supplied
    # EvidenceAssembler output; None for the default chunks-only path. See
    # GenerationService.generate()'s `evidence` parameter.
    evidence: Optional[list[EvidenceItem]] = None
    # What compression achieved, or None when it did not run. Carried here so
    # the endpoint can put it on the generation span without re-deriving it.
    compression: Optional[object] = None
    # The token-allocator report for this request (reserves, what was kept/dropped and
    # why, answer requested vs granted). Always recorded so a short answer or a dropped
    # block is explainable from the trace instead of silently happening.
    budget: Optional[dict] = None


class GenerationService:
    def __init__(
        self, settings=None, asset_store: Optional[AssetStore] = None, metadata_store=None,
    ):
        self.settings = settings or get_settings()
        self.asset_store = asset_store or get_asset_store()
        # Lazy and optional: only actually constructed (and only if not
        # already injected) the first time entity_extraction_enabled is true
        # AND a citation is being built. Every existing caller/test that
        # never enables the feature must never touch the real metadata store
        # just from constructing this service — see _entities_for_chunks.
        self._metadata_store = metadata_store
        # Lazy, for the same reason as _metadata_store: constructing this service
        # must never build a compressor (which may import an optional package)
        # for a caller that never enables compression.
        self._compression_service = None
        # Set by every generate()/generate_stream() call so the endpoint can put
        # real numbers on the span without reaching into PreparedGeneration.
        self.last_compression = None

    @property
    def _compression(self):
        if self._compression_service is None:
            from app.services.compression.compression_service import CompressionService

            self._compression_service = CompressionService(settings=self.settings)
        return self._compression_service

    def generate(
        self, query: str, chunks: list[RetrievedChunk],
        answer_style: AnswerStyle = AnswerStyle.AUTO,
        evidence: Optional[list[EvidenceItem]] = None,
        answer_plan: Optional[AnswerPlan] = None,
        manifest_note: str = "",
        required_chunk_ids: frozenset = frozenset(),
        budget_sink: Optional[dict] = None,
    ) -> tuple[str, list[SourceAttribution], str]:
        prepared = self._prepare(
            query, chunks, answer_style, evidence, answer_plan, manifest_note, required_chunk_ids,
        )
        self.last_compression = prepared.compression if prepared else None
        if prepared is None:
            return (GROUNDED_FALLBACK, [], "")
        if budget_sink is not None and prepared.budget is not None:
            budget_sink.update(prepared.budget)

        logger.debug(
            "Calling LLM chat_completion (%d node(s) of context)...", len(prepared.chunks)
        )
        answer = chat_completion(
            messages=prepared.messages,
            temperature=self.settings.generation_temperature,
            max_tokens=prepared.max_tokens,
        )
        logger.info("LLM generation complete. Answer length: %d characters.", len(answer))
        return answer, prepared.sources, prepared.full_prompt

    def generate_stream(
        self, query: str, chunks: list[RetrievedChunk],
        answer_style: AnswerStyle = AnswerStyle.AUTO,
        evidence: Optional[list[EvidenceItem]] = None,
        answer_plan: Optional[AnswerPlan] = None,
        manifest_note: str = "",
        trace_id: Optional[str] = None,
        budget_sink: Optional[dict] = None,
        required_chunk_ids: frozenset = frozenset(),
    ) -> tuple[list[SourceAttribution], str, Iterator[str]]:
        """Streaming counterpart to `generate()`, for time-to-first-token.

        `trace_id` attributes the streamed call in the model-call ledger (see
        stream_chat_completion). `budget_sink`, when given, is filled with the token
        budget report for THIS request (the service is shared, so per-request data
        must not live on `self`).

        Returns (sources, full_prompt, delta_iterator) rather than yielding
        everything from one generator: sources and the full prompt are known
        immediately — they come from context assembly, not from anything the
        model has said — so the caller (the SSE endpoint) can emit a `sources`
        event to the client BEFORE the first answer token even arrives, instead
        of waiting on a generator to yield a "header" item first.

        `delta_iterator` does nothing until the caller starts consuming it —
        the actual LLM connection only opens once iteration begins.
        """
        prepared = self._prepare(
            query, chunks, answer_style, evidence, answer_plan, manifest_note, required_chunk_ids,
        )
        self.last_compression = prepared.compression if prepared else None
        if prepared is None:
            def _fallback() -> Iterator[str]:
                yield GROUNDED_FALLBACK
            return [], "", _fallback()

        logger.debug(
            "Calling LLM stream_chat_completion (%d node(s) of context)...", len(prepared.chunks)
        )
        if budget_sink is not None and prepared.budget is not None:
            budget_sink.update(prepared.budget)
        deltas = stream_chat_completion(
            messages=prepared.messages,
            temperature=self.settings.generation_temperature,
            max_tokens=prepared.max_tokens,
        )
        return prepared.sources, prepared.full_prompt, deltas

    def _prepare(
        self, query: str, chunks: list[RetrievedChunk], answer_style: AnswerStyle,
        evidence: Optional[list[EvidenceItem]] = None,
        answer_plan: Optional[AnswerPlan] = None,
        manifest_note: str = "",
        required_chunk_ids: frozenset = frozenset(),
    ) -> Optional[PreparedGeneration]:
        """Build the grounded, context-fitted request. Shared by both the
        blocking and streaming entry points — see `PreparedGeneration`.

        `evidence`, when given, must be the SAME length and order as
        `chunks` (EvidenceAssembler output built from these exact chunks) —
        it switches context-block labels and citations from positional
        ([1], [2]) to stable evidence_ids ([E1], [E2]) and lets `_to_source`
        stamp SourceAttribution.evidence_id without a second lookup."""
        if not chunks:
            logger.info("No chunks provided to GenerationService; returning fallback response.")
            return None
        if evidence is not None and len(evidence) != len(chunks):
            logger.warning(
                "evidence list length (%d) does not match chunks (%d); ignoring evidence for this request.",
                len(evidence), len(chunks),
            )
            evidence = None

        logger.info("Generating an answer from %d context nodes (query: %d chars).", len(chunks), len(query or ""))

        context_blocks, attached_images = self._build_context(chunks, evidence)

        user_prompt = GENERATION_USER_PROMPT_TEMPLATE.format(
            context_blocks=context_blocks,
            query=query
        )

        prompt_version = getattr(self.settings, "generation_prompt_version", "v2")
        system_prompt = GENERATION_SYSTEM_PROMPTS.get(prompt_version, GENERATION_SYSTEM_PROMPT)
        if any(c.node_type != NodeType.TEXT for c in chunks):
            system_prompt += GENERATION_MULTIMODAL_ADDENDUM
        # Style is appended AFTER the grounding rules so it can only narrow the
        # shape of the answer, never loosen what the model is allowed to say.
        style_key = getattr(answer_style, "value", answer_style)
        system_prompt += ANSWER_STYLE_PROMPTS.get(style_key, "")
        system_prompt += _answer_plan_addendum(answer_plan)
        # What retrieval did and did not find for each part of the question (see
        # services/evidence/manifest.py). Appended last, like the plan: it can say
        # "there is nothing on B" or "the sources disagree", never widen what is allowed.
        system_prompt += manifest_note or ""

        # A multimodal turn is a list of content parts: the images first, each
        # labelled with the block it belongs to, then the text prompt. Images
        # lead because the model must have seen them before it reads the
        # instruction that refers to them by block number.
        if attached_images:
            user_content: list = []
            for block_number, image_bytes, label in attached_images:
                user_content.append({
                    "type": "text",
                    "text": f"Image for context block [{block_number}]{label}:",
                })
                user_content.append(image_content_part(image_bytes))
            user_content.append({"type": "text", "text": user_prompt})
        else:
            user_content = user_prompt

        # Fit the request to the model's context window BEFORE sending it.
        # Retrieval has no idea how big the window is, so a long context plus a
        # detailed-length answer can exceed it — which the endpoint rejects with
        # a 400 rather than truncating.
        desired_tokens = ANSWER_STYLE_MAX_TOKENS.get(style_key, 800)
        (
            max_tokens, chunks, evidence, context_blocks, attached_images,
            user_content, user_prompt, compression_stats, budget_report,
        ) = self._fit_to_context(
            query, chunks, evidence, system_prompt, desired_tokens,
            context_blocks, attached_images, answer_style, required_chunk_ids,
        )

        full_prompt = f"[SYSTEM]\n{system_prompt}\n\n[USER]\n{user_prompt}"
        if attached_images:
            full_prompt += (
                f"\n\n[ATTACHED IMAGES] blocks: "
                f"{', '.join(str(n) for n, _, _ in attached_images)}"
            )

        entities_by_node = self._entities_for_chunks(chunks)
        sources = [
            self._to_source(
                c, entities_by_node.get(c.chunk_id, []),
                evidence[i] if evidence else None,
            )
            for i, c in enumerate(chunks)
        ]
        return PreparedGeneration(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            max_tokens=max_tokens,
            chunks=chunks,
            sources=sources,
            full_prompt=full_prompt,
            evidence=evidence,
            compression=compression_stats,
            budget=budget_report,
        )

    # -- Context budgeting --------------------------------------------------

    def _fit_to_context(
        self, query: str, chunks: list[RetrievedChunk], evidence: Optional[list[EvidenceItem]],
        system_prompt: str, desired_tokens: int, context_blocks: str,
        attached_images: list[tuple[str, bytes, str]],
        answer_style: AnswerStyle = AnswerStyle.AUTO,
        required_chunk_ids: frozenset = frozenset(),
    ):
        """Fit the request to the model's context window with the central allocator.

        The budget is planned, not patched: `app.core.token_allocator.allocate` reserves
        system / question / template / (verification) tokens, asks for the style's answer
        budget, and spends what is left on evidence. It protects the best support of every
        required fact, and gives up evidence in a fixed order (redundant and unscored
        blocks first, answer-length flex only for the `auto` style, lowest value-per-token
        next). See that module for the lever order; the report it returns is attached to
        the generation span so every cut is explainable.

        Evidence compression (§19) still runs first when the full set cannot fit at the
        requested answer size, because a source kept at reduced detail beats a dropped one.

        The window is RESOLVED, not assumed (app/core/model_context.py): this deployment
        once shipped with llm_context_tokens=16385 while the endpoint's real limit is 8192.
        """
        from app.core.token_allocator import DEFAULT_STYLE_BUDGETS, Block, allocate
        from app.core.tokens import IMAGE_PROMPT_TOKENS, count_tokens

        resolved = resolve_context_window(self.settings)
        window = resolved.total_tokens
        margin = getattr(self.settings, "llm_context_safety_margin", 512)
        floor = getattr(self.settings, "llm_min_output_tokens", 256)
        headroom = getattr(self.settings, "llm_token_estimate_headroom", 1.12)
        budget = window - margin
        style_key = getattr(answer_style, "value", answer_style)
        style_target = ANSWER_STYLE_MAX_TOKENS.get(style_key, desired_tokens)

        def measure(blocks_text: str, images: list) -> tuple[int, str]:
            prompt = GENERATION_USER_PROMPT_TEMPLATE.format(
                context_blocks=blocks_text, query=query
            )
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ]
            estimated = count_message_tokens(messages, image_count=len(images))
            # Scale up for tokenizer drift: we count with cl100k_base, the server
            # counts with Gemma's tokenizer, and the gap grows with the prompt.
            return int(estimated * headroom), prompt

        prompt_tokens, user_prompt = measure(context_blocks, attached_images)

        # What is left once the unavoidable part of the prompt (system rules + template + question)
        # is paid for. The answer floor is capped to a share of it, so a small window is not asked
        # for a floor that leaves no room for evidence at all.
        base_tokens, _ = measure("", [])
        room_after_fixed = max(0, budget - base_tokens)
        _, style_floor = DEFAULT_STYLE_BUDGETS.get(style_key, (style_target, floor))
        floor_eff = min(style_floor, max(floor, int(0.3 * room_after_fixed)))
        style_budgets = {style_key: (style_target, floor_eff)}

        # Compression first: shortening a source beats losing it. An explicit answer length must fit
        # at its requested size; `auto` only has to fit at its floor (it flexes, see the allocator).
        compression_stats = None
        if evidence and self._compression.enabled:
            needed = style_target if style_key != "auto" else floor_eff
            over_budget = prompt_tokens + needed > budget
            always = getattr(self.settings, "compression_mode", "on_demand") == "always"
            if over_budget or always:
                evidence, compression_stats = self._compression.compress_evidence(
                    query, evidence,
                    token_budget=max(256, room_after_fixed - needed) if over_budget else None,
                )
                if compression_stats.items_compressed:
                    context_blocks, attached_images = self._build_context(chunks, evidence)
                    prompt_tokens, user_prompt = measure(context_blocks, attached_images)

        # Per-block cost: body + its metadata/citation header + any attached image.
        blocks: list[Block] = []
        for i, chunk in enumerate(chunks):
            one_text, one_images = self._build_context(
                [chunk], [evidence[i]] if evidence else None,
            )
            via = getattr(chunk, "retrieved_via", "search")
            blocks.append(Block(
                key=i,
                tokens=count_tokens(one_text) + 2 + len(one_images) * IMAGE_PROMPT_TOKENS,
                rank=i,
                kind="graph" if via in ("graph", "entity") else chunk.node_type.value,
                protected=chunk.chunk_id in required_chunk_ids,
                scored=via not in ("graph", "entity") or getattr(chunk, "relevance", None) is not None,
                text=getattr(chunk, "display_text", None) or getattr(chunk, "text", "") or "",
                page=getattr(chunk, "page_number", None),
            ))

        base_messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": GENERATION_USER_PROMPT_TEMPLATE.format(context_blocks="", query=query)},
        ]
        system_tokens = count_message_tokens([base_messages[0]])
        question_tokens = count_tokens(query)
        template_tokens = max(0, count_message_tokens(base_messages) - system_tokens - question_tokens)

        allocation = allocate(
            window=window, safety_margin=margin, headroom=headroom,
            system_tokens=system_tokens, question_tokens=question_tokens,
            template_tokens=template_tokens,
            verification_reserve=int(getattr(self.settings, "llm_verification_reserve_tokens", 0) or 0),
            blocks=blocks, style=style_key, style_budgets=style_budgets,
        )
        desired_tokens = allocation.answer_tokens
        budget_report = allocation.report
        budget_report["window_source"] = resolved.source
        budget_report["compression"] = bool(compression_stats and compression_stats.items_compressed)

        if len(allocation.keep) < len(chunks):
            chunks = [chunks[k] for k in allocation.keep]
            if evidence:
                evidence = [evidence[k] for k in allocation.keep]
            context_blocks, attached_images = self._build_context(chunks, evidence)
            prompt_tokens, user_prompt = measure(context_blocks, attached_images)
            logger.warning(
                "Context budget: kept %d of %d block(s) (window %d, source=%s); dropped: %s. "
                "Answer budget %d (requested %d).",
                len(chunks), budget_report["blocks_in"], window, resolved.source,
                ", ".join(f"#{d['key']}:{d['reason']}" for d in budget_report["dropped"]),
                desired_tokens, budget_report["answer"]["requested"],
            )

        # Authoritative re-measure of the real rendered prompt (the allocator works from
        # per-block estimates). Trim only if rounding left it over; never below one block.
        while chunks and prompt_tokens + desired_tokens > budget and len(chunks) > 1:
            drop_at = next(
                (i for i in range(len(chunks) - 1, -1, -1) if chunks[i].chunk_id not in required_chunk_ids),
                len(chunks) - 1,
            )
            budget_report["dropped"].append({
                "key": drop_at, "reason": "final_remeasure", "tokens": 0,
                "protected": chunks[drop_at].chunk_id in required_chunk_ids,
            })
            chunks = chunks[:drop_at] + chunks[drop_at + 1:]
            if evidence:
                evidence = evidence[:drop_at] + evidence[drop_at + 1:]
            context_blocks, attached_images = self._build_context(chunks, evidence)
            prompt_tokens, user_prompt = measure(context_blocks, attached_images)

        # The §18 assertion, checked BEFORE sending rather than discovered from a 400
        # afterwards. It can only fail when a single block plus the system prompt already
        # exceeds the window, a real condition worth naming in the log.
        if prompt_tokens + desired_tokens > budget:
            logger.error(
                "Context budget still exceeded after allocation: prompt ~%d + output %d > %d "
                "(window %d, source=%s). Sending with the answer floor; the provider may reject it.",
                prompt_tokens, desired_tokens, budget, window, resolved.source,
            )
            desired_tokens = max(1, min(desired_tokens, floor))
            budget_report["over_budget"] = True

        budget_report["prompt_tokens"] = prompt_tokens
        budget_report["answer"]["granted"] = desired_tokens
        budget_report["answer"]["reduced"] = desired_tokens < budget_report["answer"]["requested"]
        budget_report["blocks_kept"] = len(chunks)

        # Rebuild the multimodal payload, since the block numbering may have moved.
        if attached_images:
            user_content: list = []
            for block_number, image_bytes, label in attached_images:
                user_content.append({
                    "type": "text",
                    "text": f"Image for context block [{block_number}]{label}:",
                })
                user_content.append(image_content_part(image_bytes))
            user_content.append({"type": "text", "text": user_prompt})
        else:
            user_content = user_prompt

        return (
            max(1, desired_tokens), chunks, evidence, context_blocks,
            attached_images, user_content, user_prompt, compression_stats, budget_report,
        )

    # -- Context assembly ---------------------------------------------------

    def _build_context(
        self, chunks: list[RetrievedChunk], evidence: Optional[list[EvidenceItem]] = None,
    ) -> tuple[str, list[tuple[str, bytes, str]]]:
        """Render the numbered/labelled context blocks and collect images to
        attach.

        Returns (context_blocks_text, [(block_label, image_bytes, label)]).
        `block_label` is the positional index ("1", "2", ...) by default, or
        the evidence_id ("E1", "E2", ...) when `evidence` is supplied — see
        `_block_header`.
        """
        want_images = bool(
            self.settings.multimodal_enabled and self.settings.multimodal_generation_enabled
        )
        image_budget = self.settings.max_images_in_context

        blocks: list[str] = []
        attached: list[tuple[str, bytes, str]] = []

        for index, chunk in enumerate(chunks, start=1):
            evidence_item = evidence[index - 1] if evidence else None
            block_label = evidence_item.evidence_id if evidence_item else str(index)
            header = self._block_header(block_label, chunk)
            body = self._block_body(chunk, evidence_item)
            blocks.append(_neutralise_fence(f"{header}\n{body}"))

            if (
                want_images
                and chunk.node_type == NodeType.IMAGE
                and chunk.asset_path
                and len(attached) < image_budget
            ):
                data = self.asset_store.read(chunk.asset_path)
                if data:
                    label = f" — {chunk.caption}" if chunk.caption else ""
                    attached.append((block_label, data, label))

        if want_images:
            skipped = sum(
                1 for c in chunks if c.node_type == NodeType.IMAGE and c.asset_path
            ) - len(attached)
            if skipped > 0:
                logger.info(
                    "%d retrieved figure(s) not attached (cap=%d); their descriptions are still in context.",
                    skipped, image_budget,
                )

        return "\n\n".join(blocks), attached

    @staticmethod
    def _block_header(label: str, chunk: RetrievedChunk) -> str:
        parts = [
            f"[{label}] type={chunk.node_type.value}",
            f"document_id={chunk.document_id}",
        ]
        if getattr(chunk, "document_name", ""):
            # The filename is the only thing that tells two versions of one
            # document apart, and the only name the model can use to say which
            # document an answer came from.
            parts.append(f"document={_header_field(chunk.document_name)}")
        parts += [
            (
                f"page={chunk.page_number}-{chunk.page_end}"
                if chunk.page_end and chunk.page_end != chunk.page_number
                else f"page={chunk.page_number}"
            ),
        ]
        if chunk.section_path:
            parts.append(f"section={_header_field(chunk.section_path)}")
        if chunk.caption:
            parts.append(f"caption={_header_field(chunk.caption, 240)}")
        if chunk.retrieved_via == "graph" and chunk.graph_rel_type:
            # Say so plainly: this block is here because it is structurally
            # attached to another block, not because it matched the question.
            parts.append(f"context_for_block(rel={chunk.graph_rel_type})")
        elif chunk.retrieved_via == "entity" and chunk.graph_rel_type:
            # Same transparency, for the semantic (entity-graph) case: this
            # block is here because it discusses the same entity as another
            # block, not because it matched the question either.
            parts.append(f"related_via({chunk.graph_rel_type})")
        return "(" + ", ".join(parts) + ")"

    @staticmethod
    def _block_body(chunk: RetrievedChunk, evidence_item: Optional[EvidenceItem] = None) -> str:
        # When an EvidenceItem exists for this block, its own
        # to_generation_text() IS the canonical body — not a second,
        # independently-derived read of chunk.display_text (Section 15 of
        # the grounded-synthesis upgrade: generation and evaluation must
        # serialize the SAME evidence the SAME way). EvidenceAssembler sets
        # EvidenceItem.content = chunk.display_text at assembly time, so the
        # VALUE was always identical — this makes that a real dependency
        # instead of a coincidence two call sites happened to agree on.
        if evidence_item is not None:
            return evidence_item.to_generation_text()
        # `display_text` gives a table its complete markdown rather than the
        # indexed blob (which may be truncated and is padded with
        # search-oriented boilerplate the model does not need).
        return chunk.display_text

    def _to_source(
        self, chunk: RetrievedChunk, entities: Optional[list[EntityRef]] = None,
        evidence_item: Optional[EvidenceItem] = None,
    ) -> SourceAttribution:
        return SourceAttribution(
            document_id=chunk.document_id,
            document_name=getattr(chunk, "document_name", "") or "",
            page_number=chunk.page_number,
            page_end=chunk.page_end,
            parva=chunk.parva,
            section_no=chunk.section_no,
            chunk_id=chunk.chunk_id,
            snippet=(chunk.table_markdown or chunk.text)[:200],
            node_type=chunk.node_type,
            caption=chunk.caption,
            section_path=chunk.section_path,
            asset_url=(
                f"/api/assets/{chunk.chunk_id}"
                if chunk.node_type == NodeType.IMAGE and chunk.asset_path
                else None
            ),
            table_markdown=chunk.table_markdown,
            from_graph=(chunk.retrieved_via == "graph"),
            entities=entities or [],
            evidence_id=evidence_item.evidence_id if evidence_item else None,
            relevance=_round_relevance(getattr(chunk, 'relevance', None)),
        )

    def _entities_for_chunks(self, chunks: list[RetrievedChunk]) -> dict[str, list[EntityRef]]:
        """Which entities (phase 1/2 of the knowledge graph) each chunk
        mentions, batched into ONE query rather than one per source. Returns
        {} whenever the feature is off or the lookup fails — entity
        references on a citation are enrichment, never allowed to affect
        whether an answer is generated."""
        if not getattr(self.settings, "entity_extraction_enabled", False):
            return {}
        try:
            if self._metadata_store is None:
                from app.db.metadata_store import get_metadata_store
                self._metadata_store = get_metadata_store()
            return self._metadata_store.get_entities_for_nodes([c.chunk_id for c in chunks])
        except Exception:  # noqa: BLE001 — citations must still render without entity refs
            logger.warning("Failed to fetch entity references for citations.", exc_info=True)
            return {}

    def generate_fallback(self, query: str) -> str:
        """Produce a courteous, well-formatted low-confidence message when the
        MCP gate blocks a response. Built from the QUESTION ONLY (never the
        rejected answer or context), so it cannot leak unfaithful content.
        Falls back to the canonical static string if the LLM call fails."""
        try:
            message = chat_completion(
                messages=[
                    {"role": "system", "content": LOW_CONFIDENCE_SYSTEM_PROMPT},
                    {"role": "user", "content": LOW_CONFIDENCE_USER_PROMPT_TEMPLATE.format(query=query)},
                ],
                temperature=0.3,
                max_tokens=200,
            )
            message = (message or "").strip()
            return message or GROUNDED_FALLBACK
        except Exception:
            logger.exception("Low-confidence message generation failed; using static fallback.")
            return GROUNDED_FALLBACK
