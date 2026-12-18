"""
Vision stage: turn an extracted figure into the text that represents it in the
index.

This is the hinge of the whole image path. BGE-M3 embeds text, not pixels, so
an image node's retrievability is exactly as good as the description written
here — which is why the prompt asks for literal, searchable wording (axis
labels, series names, transcribed text) rather than prose a human would enjoy.

Failure is always non-fatal: if the vision endpoint is down or answers with
garbage, the node still gets indexed on its caption and surrounding text. A
figure that retrieves poorly is a far better outcome than a document that
fails to ingest.
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Optional

from app.core.config import get_settings
from app.core.llm_client import chat_completion
from app.core.logger import get_logger
from app.core.prompts import (
    PAGE_OCR_SYSTEM_PROMPT,
    PAGE_OCR_TEMPLATE,
    VISION_CONTEXT_BLOCK_TEMPLATE,
    VISION_DESCRIBE_TEMPLATE,
    VISION_SYSTEM_PROMPT,
)
from app.models.schemas import NodeType
from app.services.ingestion.document_model import DocumentNode
from app.services.ingestion.image_utils import image_content_part

logger = get_logger(__name__)

# The model's own way of saying "I looked, and this isn't actually a text
# page" — falls back to a normal figure description rather than indexing
# nothing (or worse, a near-empty transcription).
_NOT_A_TEXT_PAGE = "[NOT A TEXT PAGE]"


@dataclass
class PageTranscription:
    """A whole page's text, recovered by vision because pdfplumber found no
    real text layer on it (see parsers.py's page_ocr_candidate). Distinct
    from ImageDescription: this node is being reclassified to NodeType.TEXT,
    not indexed as a figure — see VisionService.describe_nodes."""
    text: str


@dataclass
class ImageDescription:
    image_kind: str = "other"
    title: str = ""
    description: str = ""
    visible_text: str = ""
    data_points: str = ""

    def to_index_text(self) -> str:
        """Assemble the searchable blob. Ordered most- to least-distinctive so
        that a truncating embedder still keeps the identifying parts."""
        parts = []
        if self.title:
            parts.append(self.title)
        if self.description:
            parts.append(self.description)
        if self.data_points:
            parts.append(f"Values: {self.data_points}")
        if self.visible_text:
            parts.append(f"Text in image: {self.visible_text}")
        if self.image_kind:
            parts.append(f"({self.image_kind})")
        return "\n".join(parts).strip()


class VisionService:
    """Describes image nodes. `describe_fn`/`transcribe_fn` are injectable
    for testing."""

    def __init__(self, describe_fn=None, transcribe_fn=None, settings=None):
        self.settings = settings or get_settings()
        self._describe_fn = describe_fn or self._call_vision_model
        self._transcribe_fn = transcribe_fn or self._call_page_ocr_model

    def enabled(self) -> bool:
        return bool(self.settings.multimodal_enabled and self.settings.vision_enabled)

    def describe_nodes(
        self, nodes: list[DocumentNode], on_progress: Optional[Callable[[], None]] = None
    ) -> None:
        """Fill `description`/`ocr_text` on every image node, in place — or,
        for a node flagged `page_ocr_candidate` (parsers.py: a whole page
        whose text pdfplumber could not extract at all), RECLASSIFY it to
        NodeType.TEXT with the vision-transcribed page content, so a page
        that is really running prose is indexed and cited as text rather
        than as a figure with a page-image thumbnail.

        Descriptions are independent, so they run concurrently — this is by far
        the slowest stage of ingestion for a figure-heavy document (a measured
        ~5.4s per figure, and a 428-page book yielded 317 of them).

        `on_progress` is called once per described figure so the caller can report
        live progress; without it a multi-minute stage looks identical to a hang.
        """
        image_nodes = [n for n in nodes if n.node_type == NodeType.IMAGE and n.image_bytes]
        if not image_nodes:
            return
        if not self.enabled():
            logger.info(
                "Vision disabled; %d image node(s) will be indexed on caption/context only.",
                len(image_nodes),
            )
            return

        concurrency = max(1, min(self.settings.vision_concurrency, len(image_nodes)))
        logger.info("Describing %d image(s) with %s (concurrency=%d)...",
                    len(image_nodes), self.settings.vision_model_name, concurrency)

        def describe(node: DocumentNode):
            result = self._describe_one(node)
            if on_progress is not None:
                try:
                    on_progress()
                except Exception:  # noqa: BLE001 — never fail vision on reporting
                    pass
            return result

        if concurrency == 1:
            results = [describe(n) for n in image_nodes]
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                results = list(pool.map(describe, image_nodes))

        described = reclassified = 0
        for node, result in zip(image_nodes, results):
            if result is None:
                continue
            if isinstance(result, PageTranscription):
                node.node_type = NodeType.TEXT
                node.text = result.text
                reclassified += 1
                continue
            node.description = result.to_index_text()
            node.ocr_text = result.visible_text
            if not node.caption and result.title:
                node.caption = result.title
            described += 1

        logger.info(
            "Vision described %d/%d image(s)%s.",
            described, len(image_nodes),
            f" ({reclassified} reclassified to text via page transcription)" if reclassified else "",
        )

    def _describe_one(self, node: DocumentNode) -> Optional["ImageDescription | PageTranscription"]:
        if node.page_ocr_candidate:
            try:
                transcription = self._transcribe_fn(node)
                if transcription is not None:
                    return transcription
            except Exception:  # noqa: BLE001 — fall through to a figure description instead
                logger.debug(
                    "Page transcription failed for page %s; trying a normal figure "
                    "description instead.", node.page_number, exc_info=True,
                )
            # Either transcription cleanly determined this isn't actually a
            # text page, came back empty, or raised — all three fall through
            # to a normal figure description rather than dropping the node.
        try:
            return self._describe_fn(node)
        except Exception:  # noqa: BLE001 — never fail ingestion on one image
            logger.warning(
                "Vision description failed for image on page %s; indexing on caption/context only.",
                node.page_number, exc_info=True,
            )
            return None

    def _call_page_ocr_model(self, node: DocumentNode) -> Optional[PageTranscription]:
        raw = chat_completion(
            messages=[
                {"role": "system", "content": PAGE_OCR_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": PAGE_OCR_TEMPLATE},
                        image_content_part(node.image_bytes),
                    ],
                },
            ],
            temperature=0.0,
            max_tokens=self.settings.page_ocr_max_tokens,
            model=self.settings.vision_model_name,
        )
        text = (raw or "").strip()
        if not text or _NOT_A_TEXT_PAGE.strip("[]") in text.upper():
            return None
        # A handful of characters is noise, not a real transcription (e.g. the
        # model echoed a stray bracket) — treat it the same as "not a text page".
        if len(text) < 20:
            return None
        return PageTranscription(text=text)

    def _call_vision_model(self, node: DocumentNode) -> Optional[ImageDescription]:
        context_block = ""
        if node.caption or node.surrounding_text or node.section_path:
            context_block = VISION_CONTEXT_BLOCK_TEMPLATE.format(
                section_path=node.section_path or "(none)",
                caption=node.caption or "(none)",
                surrounding_text=(node.surrounding_text or "(none)")[:600],
            )
        prompt = VISION_DESCRIBE_TEMPLATE.format(context_block=context_block)

        raw = chat_completion(
            messages=[
                {"role": "system", "content": VISION_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        image_content_part(node.image_bytes),
                    ],
                },
            ],
            temperature=0.0,
            max_tokens=self.settings.vision_max_tokens,
            model=self.settings.vision_model_name,
        )
        return _parse_description(raw)


def _parse_description(raw: str) -> Optional[ImageDescription]:
    """Parse the model's JSON, tolerating fences and trailing prose.

    A vision model that answers in plain prose instead of JSON is still useful,
    so an unparseable response falls back to using the whole reply as the
    description rather than discarding it.
    """
    text = (raw or "").strip()
    if not text:
        return None

    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict):
                return ImageDescription(
                    image_kind=str(data.get("image_kind") or "other").strip(),
                    title=str(data.get("title") or "").strip(),
                    description=str(data.get("description") or "").strip(),
                    visible_text=str(data.get("visible_text") or "").strip(),
                    data_points=str(data.get("data_points") or "").strip(),
                )
        except (json.JSONDecodeError, TypeError):
            logger.debug("Vision response was not valid JSON; using raw text.")

    # Strip any markdown fence and take the prose as-is.
    cleaned = re.sub(r"^```[a-zA-Z]*\n?|```$", "", text).strip()
    return ImageDescription(description=cleaned) if cleaned else None


_vision_service: Optional[VisionService] = None


def get_vision_service() -> VisionService:
    global _vision_service
    if _vision_service is None:
        _vision_service = VisionService()
    return _vision_service
