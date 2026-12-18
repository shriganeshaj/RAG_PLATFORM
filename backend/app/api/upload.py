import hashlib
import logging
from pathlib import Path

from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status

from app import audit
from app.api.deps import (
    get_asset_store_dep,
    get_ingestion_service,
    get_metadata_store_dep,
    get_vector_store_dep,
)
from app.auth.authorization import AuthorizationService, Identity
from app.auth.deps import authorize_collection, get_identity
from app.core.rate_limit import check_quota
from app.auth.rbac import Permission
from app.core.config import get_settings
from app.core.hardening import check_upload_name, read_upload_capped
from app.guardrails import get_guardrails
from app.guardrails.decisions import Reason, Stage, redacted
from app.guardrails.ingestion import HEAD_BYTES, check_file_header, scan_active_content
from app.db.asset_store import AssetStore
from app.db.metadata_store import MetadataStore
from app.db.vector_store import ChromaVectorStore
from app.models.schemas import Document, DocumentStatus, new_id
from app.services.ingestion.ingestion_queue import ensure_ingestion_capacity, submit_ingestion
from app.services.ingestion.ingestion_service import IngestionService
from app.services.progress import get_progress_tracker
from app.services.retrieval.retrieval_cache import invalidate_document_cache
from app.services.summarization.summary_cache import purge_document_summaries
from app.telemetry import EventType, track_event

router = APIRouter(prefix="/api", tags=["ingestion"])
logger = logging.getLogger(__name__)


def _max_upload_bytes() -> int:
    # getattr with a default: callers (and tests) may hold a partial settings object.
    return int(getattr(get_settings(), "max_upload_mb", 256)) * 1024 * 1024


def upload_file_path(document_id: str, filename: str) -> Path:
    """The on-disk path a document's raw upload is saved at. Shared by save
    (_save_and_schedule) and delete (delete_document/delete_collection) so
    they can never drift apart."""
    suffix = Path(filename or "").suffix.lower()
    return Path(get_settings().upload_dir) / f"{document_id}{suffix}"


def delete_uploaded_file(document_id: str, filename: str) -> None:
    """Best-effort removal of a document's raw upload file. Non-fatal: a
    missing/unremovable file must not block the rest of the delete."""
    try:
        upload_file_path(document_id, filename).unlink(missing_ok=True)
    except OSError:
        logger.exception("Failed to delete uploaded file for document %s", document_id)


def _content_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _clone_reader(identity: Identity, store: MetadataStore):
    """A predicate: may this caller read the document an upload would be cloned from?

    A clone copies another document's derived data and finishes in seconds. If the
    source sits in a private knowledge base, or is restricted to people the uploader
    is not among, then both the shortcut (an oracle for "does a hidden file with
    this exact content exist?") and the `cloned_from` id in the response would reveal
    something they may not know. Such a source is ignored and the file is ingested
    afresh."""
    if identity.user_id is None:
        return lambda source: True
    service = AuthorizationService(metadata_store=store)

    def can_read(source: Document) -> bool:
        try:
            scope = service.authorize(identity, source.collection_id, Permission.DOCUMENT_READ)
        except Exception:  # noqa: BLE001 - AuthorizationError or a vanished collection: not readable
            return False
        return scope.allows_document(source.id)

    return can_read


async def _check_file_content(file: UploadFile, identity: Identity) -> None:
    """The first bytes must agree with the extension (app/guardrails/ingestion.py). Reads ~8 KB
    and rewinds, so nothing is held in memory and the capped read that follows is unaffected."""
    guardrails = get_guardrails()
    head = await file.read(HEAD_BYTES)
    await file.seek(0)
    policy = guardrails.policy_for(getattr(identity, "tenant_id", None))
    if not policy.enabled:
        return
    decision = check_file_header(file.filename, head, policy_version=policy.version)
    if decision.blocks:
        guardrails.record(decision, tenant_id=getattr(identity, "tenant_id", "") or "", user_id=identity.user_id or "")
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"{file.filename!r} does not look like a {decision.details.get('extension', '')} file.",
        )


def _flag_active_content(filename: Optional[str], content: bytes, identity: Identity) -> None:
    """Embedded scripts or macros are recorded for review, never executed or refused: the parsers
    here only extract text. An encrypted PDF is the exception, it cannot be indexed, and the
    parser reports that in its own words."""
    found = scan_active_content(filename, content)
    if not found:
        return
    decision = redacted(Stage.INGESTION, Reason.FILE_ACTIVE_CONTENT, policy_version="", markers=sorted(found))
    get_guardrails().record(decision, tenant_id=getattr(identity, "tenant_id", "") or "", user_id=identity.user_id or "")


def _save_and_schedule(
    filename: str, content: bytes, collection_id: str,
    store: MetadataStore, ingestion_service: IngestionService,
    tenant_id: str = "default", allowed_document_ids=None, owner_user_id: str = "",
    confine_clone_to_tenant: bool = False, may_clone_from=None,
) -> Document:
    """Persist an uploaded file, create its document record (status=processing),
    and queue background ingestion. Returns immediately (the async path).

    Before any of that, checks whether this exact content (by SHA-256, so a
    rename doesn't defeat it) is already known:
      - Already in THIS collection, not failed -> return that document as-is.
        No new row, no re-ingestion. Handles double-clicks and re-uploads
        after a page refresh for free, with no new response shape the
        frontend needs to special-case.
      - Indexed in ANY collection under the CURRENT ingestion settings ->
        still create a new document row (so it lists correctly in this
        collection), but queue a CLONE instead of a fresh ingest — copying
        the existing nodes/vectors/assets/graph instead of re-running
        parsing, vision description and embedding, which is what makes a
        multi-minute ingestion of a large or figure-heavy document finish in
        seconds on a repeat upload.
    """
    settings = get_settings()
    content_hash = _content_hash(content)

    if settings.duplicate_detection_enabled:
        existing = store.find_active_document_by_hash(content_hash, collection_id)
        if (
            existing is not None and allowed_document_ids is not None
            and existing.id not in allowed_document_ids
        ):
            # The match is a document the uploader may not read. Returning it
            # would hand back its id and filename; treat it as no match and let
            # the upload proceed as a fresh document.
            existing = None
        if existing is not None:
            logger.info(
                "Duplicate upload detected: '%s' already exists in collection %s as %s (status=%s).",
                filename, collection_id, existing.id, existing.status.value,
            )
            track_event(EventType.DOCUMENT_DUPLICATE_DETECTED, {
                "document_id": existing.id,
                "collection_id": collection_id,
                "extension": Path(filename or "").suffix.lower(),
                "size_bytes": len(content),
            })
            return existing

    document_id = new_id("doc")
    saved_path = upload_file_path(document_id, filename)
    saved_path.parent.mkdir(parents=True, exist_ok=True)
    saved_path.write_bytes(content)

    pipeline_version = settings.ingestion_pipeline_version
    clone_source = None
    if settings.duplicate_detection_enabled:
        if confine_clone_to_tenant:
            clone_source = store.find_clone_source(content_hash, pipeline_version, tenant_id=tenant_id)
        else:
            clone_source = store.find_clone_source(content_hash, pipeline_version)
        if clone_source is not None and may_clone_from is not None and not may_clone_from(clone_source):
            clone_source = None

    document = Document(
        id=document_id,
        collection_id=collection_id,
        filename=filename or "unknown",
        status=DocumentStatus.PROCESSING,
        content_hash=content_hash,
        pipeline_version=pipeline_version,
        cloned_from=clone_source.id if clone_source else None,
        # Denormalized from the owning collection at creation, so the
        # authorization filter on the retrieval path never has to join back.
        tenant_id=tenant_id,
    )
    try:
        store.create_document(document)
    except Exception:
        # The bytes are already on disk; without a document row nothing would ever
        # delete them (retention and delete both work from the row).
        saved_path.unlink(missing_ok=True)
        raise

    # Filename extension only, never the filename itself — a document name can
    # carry a person's name or a case reference, which is PII this layer has no
    # reason to store (§16).
    track_event(EventType.DOCUMENT_UPLOADED, {
        "document_id": document_id,
        "collection_id": collection_id,
        "extension": Path(filename or "").suffix.lower(),
        "size_bytes": len(content),
        "cloned": clone_source is not None,
    })

    # Register the job NOW, with its owner. Ingestion's own progress.start() runs
    # later on a worker that has no idea who asked; this is what lets the progress
    # panel limit "stop this upload" to the uploader (or a manager).
    get_progress_tracker().start(
        document_id, "ingestion", document.filename, stage="queued",
        collection_id=collection_id, document_id=document_id, owner_user_id=owner_user_id,
    )

    # Bounded background pool caps how many documents ingest concurrently.
    if clone_source is not None:
        logger.info(
            "Cloning %s from existing document %s (identical content, matching pipeline version).",
            document_id, clone_source.id,
        )
        submit_ingestion(
            ingestion_service.clone_from, clone_source, document_id, collection_id, document.filename,
        )
    else:
        submit_ingestion(
            ingestion_service.ingest, str(saved_path), document.filename, document_id, collection_id
        )
    return document


@router.post("/upload", response_model=Document)
async def upload_document(
    file: UploadFile,
    collection_id: str,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
    identity: Identity = Depends(get_identity),
) -> Document:
    scope = authorize_collection(
        identity, collection_id, Permission.DOCUMENT_CREATE, store=store,
    )

    # The name is client input: %r escapes control characters so a newline in a
    # filename cannot forge a log entry.
    logger.info("Upload for file: %r (collection: %s)", file.filename, collection_id)
    check_quota(identity, "upload")
    ensure_ingestion_capacity()
    # Type and size are checked BEFORE anything is read into memory or written.
    check_upload_name(file.filename)
    await _check_file_content(file, identity)
    content = await read_upload_capped(file, _max_upload_bytes())
    _flag_active_content(file.filename, content, identity)
    document = _save_and_schedule(
        file.filename, content, collection_id, store, ingestion_service, scope.tenant_id,
        scope.allowed_document_ids, identity.user_id or "", identity.user_id is not None,
        _clone_reader(identity, store),
    )
    audit.record(
        "document.upload", actor=identity, request=request, tenant_id=scope.tenant_id,
        target_type="document", target_id=document.id,
        detail={"collection_id": collection_id, "bytes": len(content), "filename": file.filename},
    )
    return document


@router.post("/upload/bulk", response_model=list[Document])
async def upload_documents_bulk(
    request: Request,
    files: list[UploadFile] = File(...),
    collection_id: str = "",
    store: MetadataStore = Depends(get_metadata_store_dep),
    ingestion_service: IngestionService = Depends(get_ingestion_service),
    identity: Identity = Depends(get_identity),
) -> list[Document]:
    """Upload many files at once. Each is saved and its ingestion queued on the
    bounded pool; the response returns immediately with all documents in
    `processing` status. Poll GET /api/documents to watch them turn `ready`."""
    if not collection_id:
        raise HTTPException(status_code=404, detail="Collection not found")
    scope = authorize_collection(
        identity, collection_id, Permission.DOCUMENT_CREATE, store=store,
    )
    if not files:
        raise HTTPException(status_code=400, detail="No files provided")

    max_files = int(getattr(get_settings(), "max_bulk_files", 50))
    if len(files) > max_files:
        raise HTTPException(status_code=413, detail=f"At most {max_files} files per upload.")
    check_quota(identity, "upload", cost=len(files))
    ensure_ingestion_capacity(len(files))
    # Validate every name first: a bad file in the middle must not leave the
    # earlier ones half-ingested.
    cap = _max_upload_bytes()
    for file in files:
        check_upload_name(file.filename)
        await _check_file_content(file, identity)
        # Starlette has already spooled each part, so its size is known without reading
        # it again. Checked for ALL files before any is saved: a 413 on file N must not
        # leave files 1..N-1 ingested behind an error response.
        if getattr(file, "size", None) is not None and file.size > cap:
            raise HTTPException(
                status_code=413,
                detail=f"{file.filename!r} is larger than the {cap // (1024 * 1024)} MB upload limit.",
            )

    logger.info("Bulk upload of %d file(s) to collection %s", len(files), collection_id)
    created: list[Document] = []
    for file in files:
        content = await read_upload_capped(file, _max_upload_bytes())
        _flag_active_content(file.filename, content, identity)
        document = _save_and_schedule(
            file.filename, content, collection_id, store, ingestion_service, scope.tenant_id,
            scope.allowed_document_ids, identity.user_id or "", identity.user_id is not None,
            _clone_reader(identity, store),
        )
        created.append(document)
        audit.record(
            "document.upload", actor=identity, request=request, tenant_id=scope.tenant_id,
            target_type="document", target_id=document.id,
            detail={"collection_id": collection_id, "bytes": len(content),
                    "filename": file.filename, "bulk": True},
        )
    return created


@router.get("/documents", response_model=list[Document])
def list_documents(
    collection_id: str,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> list[Document]:
    """Documents in a collection the caller may read.

    Restricted documents (those carrying explicit grants) are filtered out for
    callers without a grant - a listing that named them would disclose their
    existence, which is most of what a restriction is protecting.
    """
    # DOCUMENT_READ, not KNOWLEDGE_BASE_READ: a manager may see that someone else's
    # private knowledge base exists and administer it, but its content needs a grant,
    # and filenames, hashes and ingestion errors are content.
    scope = authorize_collection(
        identity, collection_id, Permission.DOCUMENT_READ, store=store,
    )
    documents = store.list_documents(collection_id)
    if scope.allowed_document_ids is None:
        return documents
    return [d for d in documents if d.id in scope.allowed_document_ids]


@router.get("/documents/{document_id}", response_model=Document)
def get_document(
    document_id: str,
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> Document:
    document = store.get_document(document_id)
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    scope = authorize_collection(
        identity, document.collection_id, Permission.DOCUMENT_READ, store=store,
    )
    if scope.allowed_document_ids is not None and document_id not in scope.allowed_document_ids:
        # 404 rather than 403: a restricted document's existence is itself
        # information the caller has not been granted.
        raise HTTPException(status_code=404, detail="Document not found")
    return document


def _purge_pinned_traces(store: MetadataStore, document_id: str) -> None:
    """Traces of questions pinned to this document hold copies of its text."""
    try:
        from app.services.retention import purge_jsonl_matching

        store.delete_traces_for(document_id=document_id)
        purge_jsonl_matching(
            getattr(get_settings(), "trace_log_path", "./data/traces.jsonl"), document_id=document_id,
        )
    except Exception:  # noqa: BLE001 - never undo a delete because cleanup failed
        logger.warning("Could not purge traces pinned to document %s.", document_id, exc_info=True)


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(
    document_id: str,
    request: Request,
    store: MetadataStore = Depends(get_metadata_store_dep),
    vector_store: ChromaVectorStore = Depends(get_vector_store_dep),
    assets: AssetStore = Depends(get_asset_store_dep),
    identity: Identity = Depends(get_identity),
) -> None:
    """Delete a document: its metadata/chunk/node rows, its graph edges, its
    vectors, its uploaded file, and every image extracted from it — so deleting
    a document actually frees the storage it used, rather than leaking it
    indefinitely."""
    document = store.get_document(document_id)
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    authorize_collection(
        identity, document.collection_id, Permission.DOCUMENT_DELETE, store=store,
    )
    # A document carrying grants is deletable only by principals granted
    # document:delete on it - the collection-level permission is not enough, or
    # a manager could remove a document they were deliberately kept away from.
    deletable = AuthorizationService(metadata_store=store).allowed_document_ids(
        identity, document.collection_id, Permission.DOCUMENT_DELETE,
    )
    if deletable is not None and document_id not in deletable:
        raise HTTPException(status_code=404, detail="Document not found")

    store.delete_document(document_id)
    vector_store.delete_document(document_id)
    delete_uploaded_file(document_id, document.filename)
    assets.delete_document(document_id)
    # Everything derived from the document goes with it. The retrieval / rerank
    # caches would otherwise keep serving its chunks until their TTL lapses, and
    # the summary cache would keep both its text (dead-letter prompts) and the
    # finished summaries the summary router answers from.
    invalidate_document_cache(document_id)
    _purge_pinned_traces(store, document_id)
    summary_path = getattr(get_settings(), "summary_cache_path", None)
    if summary_path:
        purge_document_summaries(summary_path, document_id)

    audit.record(
        "document.delete", actor=identity, request=request, tenant_id=identity.tenant_id,
        target_type="document", target_id=document_id,
        detail={"collection_id": document.collection_id, "filename": document.filename},
    )
    track_event(EventType.DOCUMENT_DELETED, {
        "document_id": document_id,
        "collection_id": document.collection_id,
        "chunk_count": document.chunk_count,
    })
