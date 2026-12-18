"""
Binary asset storage for extracted figures.

Images are kept on disk, one directory per document, and referenced from the
node record by path. They deliberately do NOT go into SQLite or Chroma: a
figure-heavy PDF can carry tens of megabytes of images, which would bloat every
metadata query and every vector-store snapshot for data that is only ever
needed whole, by id, at render or generation time.

One directory per document also makes deletion exact — removing a document is
a single rmtree, with no risk of orphaning or of deleting another document's
assets.
"""
from __future__ import annotations

import os
import shutil
import stat
import time
from pathlib import Path
from typing import Optional

from app.core.config import get_settings
from app.core.logger import get_logger

logger = get_logger(__name__)


class AssetStore:
    def __init__(self, root: Optional[str] = None):
        self.root = Path(root or get_settings().assets_dir)

    def document_dir(self, document_id: str) -> Path:
        return self.root / document_id

    def save(self, document_id: str, node_id: str, data: bytes, ext: str = "png") -> str:
        """Write one asset and return its path, stored on the node record."""
        directory = self.document_dir(document_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{node_id}.{ext.lstrip('.')}"
        path.write_bytes(data)
        return str(path)

    def read(self, asset_path: str) -> Optional[bytes]:
        """Read an asset back. Returns None if it is missing — a figure whose
        file was removed must degrade to its description, not raise."""
        # Containment first: the stored string is only as trustworthy as whatever wrote it, and an
        # image-bearing document must never be able to point generation at an arbitrary file.
        path = self.resolve(asset_path)
        if path is None:
            return None
        try:
            return path.read_bytes()
        except OSError:
            logger.warning("Asset missing on disk: %s", asset_path)
            return None

    def resolve(self, asset_path: str) -> Optional[Path]:
        """Validate that a stored path really is inside the assets root before
        anything serves it over HTTP.

        The path comes from our own database rather than from a request, but an
        endpoint that reads a file from a stored string is exactly the shape of
        a path-traversal bug, so the containment check is enforced here where
        every caller gets it.
        """
        if not asset_path:
            return None
        try:
            resolved = Path(asset_path).resolve()
            root = self.root.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            logger.warning("Refusing to serve asset outside the assets root: %s", asset_path)
            return None
        return resolved if resolved.is_file() else None

    def delete_document(self, document_id: str) -> None:
        """Remove every asset belonging to one document.

        Windows makes this harder than it looks: a directory cannot be removed
        while anything holds a handle inside it, and on this platform OneDrive
        sync, Explorer previews and antivirus scanners all take transient
        handles on freshly-written image files. A plain rmtree therefore fails
        intermittently with WinError 5 (observed in practice), leaving the
        assets on disk.

        So: clear the read-only bit and retry briefly, then fall back to
        deleting the FILES even if the directory itself cannot go. An empty
        leftover directory is harmless; leaving hundreds of megabytes of images
        behind is not.
        """
        directory = self.document_dir(document_id)
        if not directory.exists():
            return

        def _on_error(func, path, _exc_info):
            # Almost always a read-only attribute; clear it and retry once.
            try:
                os.chmod(path, stat.S_IWRITE)
                func(path)
            except OSError:
                pass

        for attempt in range(3):
            try:
                shutil.rmtree(directory, onerror=_on_error)
                logger.debug("Removed asset directory for document %s", document_id)
                return
            except OSError:
                if attempt < 2:
                    # Give the handle-holder a moment to let go.
                    time.sleep(0.3)

        # Directory is stuck; reclaim the space at least.
        removed = 0
        for child in directory.glob("*"):
            try:
                child.unlink()
                removed += 1
            except OSError:
                pass
        logger.warning(
            "Could not remove the asset directory for %s (likely a file handle held "
            "by sync/antivirus); deleted %d asset file(s) inside it instead.",
            document_id, removed,
        )


_asset_store: Optional[AssetStore] = None


def get_asset_store() -> AssetStore:
    global _asset_store
    if _asset_store is None:
        _asset_store = AssetStore()
    return _asset_store
