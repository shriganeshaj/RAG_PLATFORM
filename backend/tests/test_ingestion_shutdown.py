"""An upload cut short by the server restarting is reported as an interruption the
user can act on, not as a RuntimeError about thread pools."""
from __future__ import annotations

from types import SimpleNamespace

import app.services.ingestion.ingestion_service as ingest_mod
from app.db.metadata_store import MetadataStore
from app.models.schemas import Collection, Document, DocumentStatus
from app.services.ingestion.ingestion_service import IngestionService
from app.services.ingestion.recovery import INTERRUPTED_MESSAGE, interrupted_by_shutdown


def _service(tmp_path):
    store = MetadataStore(str(tmp_path / "meta.db"))
    store.create_collection(Collection(id="col_1", name="kb"))
    store.create_document(Document(
        id="doc_1", collection_id="col_1", filename="a.pdf", status=DocumentStatus.PROCESSING,
    ))
    svc = IngestionService(store, vector_store=None)
    svc.settings = SimpleNamespace()
    return svc, store


def test_a_shutdown_underneath_the_job_is_recognised():
    assert interrupted_by_shutdown(RuntimeError("cannot schedule new futures after interpreter shutdown"))
    assert not interrupted_by_shutdown(RuntimeError("model server returned 500"))
    assert not interrupted_by_shutdown(ValueError("cannot schedule new futures after interpreter shutdown"))


def test_ingestion_cut_off_by_a_restart_says_so(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("cannot schedule new futures after interpreter shutdown")

    monkeypatch.setattr(ingest_mod, "parse_document_structured", boom)
    svc, store = _service(tmp_path)

    svc.ingest("a.pdf", "a.pdf", "doc_1", "col_1")

    doc = store.get_document("doc_1")
    assert doc.status == DocumentStatus.FAILED
    assert doc.error == INTERRUPTED_MESSAGE


def test_any_other_failure_still_reports_what_went_wrong(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("embedding endpoint refused the request")

    monkeypatch.setattr(ingest_mod, "parse_document_structured", boom)
    svc, store = _service(tmp_path)

    svc.ingest("a.pdf", "a.pdf", "doc_1", "col_1")

    doc = store.get_document("doc_1")
    assert doc.status == DocumentStatus.FAILED
    assert "embedding endpoint refused" in doc.error
