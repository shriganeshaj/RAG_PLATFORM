"""
Tests for the whole-page transcription fallback: some PDFs render body text
as vector paths rather than real font glyphs, so pdfplumber's glyph-based
extraction finds zero characters on the page even though it's an ordinary
page of prose. Without this fallback, the whole page falls through to the
figure pipeline and gets indexed as an IMAGE node — citations then show a
misleading page-image thumbnail for what is really running text.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.models.schemas import Chunk, DocumentStatus, NodeType
from app.services.ingestion.document_model import DocumentNode, ParsedDocument
from app.services.ingestion.parsers import _region_area_ratio
from app.services.ingestion.vision_service import (
    ImageDescription,
    PageTranscription,
    VisionService,
)


# ─── parsers._region_area_ratio ────────────────────────────────────────────

def test_region_area_ratio_full_page():
    page_bbox = (0.0, 0.0, 600.0, 800.0)
    region = (0.0, 0.0, 600.0, 800.0)
    assert _region_area_ratio(region, page_bbox) == pytest.approx(1.0)


def test_region_area_ratio_quarter_page():
    page_bbox = (0.0, 0.0, 600.0, 800.0)
    region = (0.0, 0.0, 300.0, 400.0)
    assert _region_area_ratio(region, page_bbox) == pytest.approx(0.25)


def test_region_area_ratio_clipped_to_page_bbox_not_origin():
    # A region offset from the page's own origin (a page that doesn't start at 0,0).
    page_bbox = (50.0, 50.0, 250.0, 250.0)  # 200x200 page
    region = (50.0, 50.0, 150.0, 250.0)     # half the width, full height
    assert _region_area_ratio(region, page_bbox) == pytest.approx(0.5)


# ─── VisionService: page-transcription branching ───────────────────────────

def _candidate_node(page_ocr_candidate=True):
    return DocumentNode(
        node_type=NodeType.IMAGE, page_number=12, image_bytes=b"fake-png-bytes",
        page_ocr_candidate=page_ocr_candidate,
    )


def _settings():
    return SimpleNamespace(
        multimodal_enabled=True, vision_enabled=True, vision_concurrency=1,
        vision_model_name="m", vision_max_tokens=500, page_ocr_max_tokens=2000,
    )


def test_page_ocr_candidate_reclassified_to_text_on_successful_transcription():
    node = _candidate_node(page_ocr_candidate=True)
    service = VisionService(
        describe_fn=lambda n: pytest.fail("must not call the figure-description path"),
        transcribe_fn=lambda n: PageTranscription(text="Weak AI simply states that some thinking-like features..."),
        settings=_settings(),
    )

    service.describe_nodes([node])

    assert node.node_type == NodeType.TEXT
    assert node.text.startswith("Weak AI")


def test_page_ocr_candidate_falls_back_to_figure_description_when_not_a_text_page():
    node = _candidate_node(page_ocr_candidate=True)
    calls = []
    service = VisionService(
        describe_fn=lambda n: calls.append("describe") or ImageDescription(description="a photo of a robot"),
        transcribe_fn=lambda n: None,  # model determined: not actually a text page
        settings=_settings(),
    )

    service.describe_nodes([node])

    assert calls == ["describe"]
    assert node.node_type == NodeType.IMAGE  # NOT reclassified
    assert "robot" in node.description


def test_non_candidate_node_never_calls_transcribe_fn():
    node = _candidate_node(page_ocr_candidate=False)
    service = VisionService(
        describe_fn=lambda n: ImageDescription(description="a chart"),
        transcribe_fn=lambda n: pytest.fail("must not call transcribe_fn for a non-candidate node"),
        settings=_settings(),
    )

    service.describe_nodes([node])

    assert node.node_type == NodeType.IMAGE
    assert "a chart" in node.description


def test_page_ocr_transcription_failure_falls_back_gracefully():
    """A raised exception during transcription must degrade to the normal
    figure-description path, not crash ingestion."""
    node = _candidate_node(page_ocr_candidate=True)

    def boom(n):
        raise RuntimeError("vision endpoint down")

    service = VisionService(
        describe_fn=lambda n: ImageDescription(description="fallback description"),
        transcribe_fn=boom,
        settings=_settings(),
    )

    service.describe_nodes([node])  # must not raise

    assert node.node_type == NodeType.IMAGE
    assert "fallback description" in node.description


# ─── VisionService._call_page_ocr_model (the real implementation) ─────────

def test_call_page_ocr_model_returns_transcription(monkeypatch):
    import app.services.ingestion.vision_service as module

    monkeypatch.setattr(module, "chat_completion", lambda **kw: "Weak AI simply states that some \"thinking-like\" features can be added to computers.")
    service = VisionService(settings=_settings())

    result = service._call_page_ocr_model(_candidate_node())

    assert isinstance(result, PageTranscription)
    assert "thinking-like" in result.text


def test_call_page_ocr_model_returns_none_for_sentinel(monkeypatch):
    import app.services.ingestion.vision_service as module

    monkeypatch.setattr(module, "chat_completion", lambda **kw: "[NOT A TEXT PAGE]")
    service = VisionService(settings=_settings())

    assert service._call_page_ocr_model(_candidate_node()) is None


def test_call_page_ocr_model_returns_none_for_empty_or_short_response(monkeypatch):
    import app.services.ingestion.vision_service as module

    monkeypatch.setattr(module, "chat_completion", lambda **kw: "")
    service = VisionService(settings=_settings())
    assert service._call_page_ocr_model(_candidate_node()) is None

    monkeypatch.setattr(module, "chat_completion", lambda **kw: "ok")  # too short to be a real transcription
    assert service._call_page_ocr_model(_candidate_node()) is None


# ─── IngestionService._build_image_chunks: reclassified node handling ──────

def test_build_image_chunks_reclassified_node_becomes_one_text_chunk(tmp_path):
    from app.services.ingestion.ingestion_service import IngestionService

    class _FakeStore:
        pass

    svc = IngestionService(_FakeStore(), vector_store=None, asset_store=_FakeAssetStore())
    svc.settings = _settings()

    node = DocumentNode(
        node_type=NodeType.TEXT,  # already reclassified by vision before this runs
        page_number=3, text="Transcribed page content here.",
    )
    parsed = ParsedDocument(nodes=[node], page_count=3)
    reserved = {id(node): 5}

    out = svc._build_image_chunks(parsed, "doc_1", "col_1", reserved)

    assert len(out) == 1
    produced_node, chunks = out[0]
    assert produced_node is node
    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.node_type == NodeType.TEXT
    assert chunk.text == "Transcribed page content here."
    assert chunk.node_index == 5
    assert chunk.asset_path is None  # no image asset for a reclassified text chunk


def test_build_image_chunks_still_handles_genuine_image_nodes(tmp_path):
    from app.services.ingestion.ingestion_service import IngestionService

    class _FakeStore:
        pass

    svc = IngestionService(_FakeStore(), vector_store=None, asset_store=_FakeAssetStore())
    svc.settings = _settings()

    node = DocumentNode(
        node_type=NodeType.IMAGE, page_number=1, image_bytes=b"png-bytes",
        description="a real chart\n(chart)",
    )
    parsed = ParsedDocument(nodes=[node], page_count=1)
    reserved = {id(node): 2}

    out = svc._build_image_chunks(parsed, "doc_1", "col_1", reserved)

    assert len(out) == 1
    _node, chunks = out[0]
    assert chunks[0].node_type == NodeType.IMAGE
    assert chunks[0].asset_path is not None  # a genuine image DOES get an asset


class _FakeAssetStore:
    def save(self, document_id, node_id, data, ext="png"):
        return f"/assets/{document_id}/{node_id}.{ext}"
