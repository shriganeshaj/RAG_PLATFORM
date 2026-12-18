"""
Serves extracted figures so the dashboard can show the actual image a citation
points at, rather than a paragraph of description standing in for it.

Assets are addressed by NODE ID, never by path: the caller names a node, and
the on-disk location is resolved from the node record and then checked to be
inside the assets root. A path supplied by a caller is never opened.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.api.deps import get_asset_store_dep, get_metadata_store_dep
from app.auth.authorization import Identity
from app.auth.deps import authorize_collection, get_identity
from app.auth.rbac import Permission
from app.core.logger import get_logger
from app.db.asset_store import AssetStore
from app.db.metadata_store import MetadataStore
from app.models.schemas import Chunk, NodeType
from app.services.ingestion.image_utils import mime_for_extension

router = APIRouter(prefix="/api", tags=["assets"])
logger = get_logger(__name__)


@router.get("/assets/{node_id}")
def get_asset(
    node_id: str,
    store: MetadataStore = Depends(get_metadata_store_dep),
    assets: AssetStore = Depends(get_asset_store_dep),
    identity: Identity = Depends(get_identity),
) -> Response:
    nodes = store.get_nodes([node_id])
    if not nodes:
        raise HTTPException(status_code=404, detail="Node not found")

    node = nodes[0]
    scope = authorize_collection(identity, node.collection_id, Permission.DOCUMENT_READ, store=store)
    if not scope.allows_document(node.document_id):
        # A figure of a restricted document is the document's content. Same 404 as
        # a missing node so the id space cannot be probed for restricted figures.
        raise HTTPException(status_code=404, detail="Node not found")
    if node.node_type != NodeType.IMAGE or not node.asset_path:
        raise HTTPException(status_code=404, detail="Node has no image asset")

    path = assets.resolve(node.asset_path)
    if path is None:
        raise HTTPException(status_code=404, detail="Asset file is missing")

    data = path.read_bytes()
    return Response(
        content=data,
        media_type=mime_for_extension(path.suffix),
        # Assets are immutable once ingested — a node id always refers to the
        # same bytes — so they can be cached hard.
        # `private`: a shared cache must not hand one tenant's figure to another.
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.get("/documents/{document_id}/nodes", response_model=list[Chunk])
def list_document_nodes(
    document_id: str,
    node_type: str | None = None,
    # Bounded both ways: `limit=0`/negative would otherwise mean "no limit" to the
    # store and return every node (full text) of a document in one response.
    limit: int = Query(default=500, ge=1, le=2000),
    store: MetadataStore = Depends(get_metadata_store_dep),
    identity: Identity = Depends(get_identity),
) -> list[Chunk]:
    """Inspect what a document actually produced, in reading order.

    This is the direct answer to "did my tables and images get stored
    properly?" — it shows every node with its modality, caption, page and
    section, without going through retrieval.
    """
    document = store.get_document(document_id)
    if not document:
        raise HTTPException(status_code=404, detail="Document not found")
    scope = authorize_collection(
        identity, document.collection_id, Permission.DOCUMENT_READ, store=store,
    )
    if not scope.allows_document(document_id):
        raise HTTPException(status_code=404, detail="Document not found")

    types = None
    if node_type:
        try:
            types = [NodeType(node_type)]
        except ValueError:
            valid = ", ".join(t.value for t in NodeType)
            raise HTTPException(
                status_code=400, detail=f"node_type must be one of: {valid}"
            ) from None

    return store.list_nodes(document_id=document_id, node_types=types, limit=limit)
