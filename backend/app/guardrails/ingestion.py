"""Guardrails for what an upload really is.

`hardening.check_upload_name` accepts a file by its EXTENSION, which the sender chooses. This module
checks that the first bytes agree with it, before the file is stored or parsed, so an executable
renamed to .pdf, or a binary posing as .txt, is refused at the door instead of reaching a parser.

  check_file_header()   magic-number agreement for each allowed type (cheap: reads ~8 KB)
  scan_active_content() markers of embedded scripts, launch actions and macros in a PDF/Office file.
                        Parsers here never execute any of it, so these are FLAGGED for review rather
                        than refused, except an encrypted PDF which cannot be indexed at all.

Resource ceilings (size, zip expansion, page count, pixel count, parsed text) already exist in
services/ingestion/limits.py and are enforced where the file is parsed; this module does not repeat them.
Malware scanning is deployment-specific (ClamAV or a vendor service) and is NOT implemented here; see
docs/GUARDRAILS.md for where it plugs in.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from app.guardrails.decisions import GuardrailDecision, Reason, Stage, allow, reject

HEAD_BYTES = 8192
_SCAN_BYTES = 4 * 1024 * 1024

_MAGIC = {
    ".pdf": (b"%PDF-",),
    ".docx": (b"PK\x03\x04",),
    ".xlsx": (b"PK\x03\x04",),
    ".xlsm": (b"PK\x03\x04",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".bmp": (b"BM",),
    ".tif": (b"II*\x00", b"MM\x00*"),
    ".tiff": (b"II*\x00", b"MM\x00*"),
}
_TEXT = {".txt", ".md", ".csv"}

# Executables and archives that must never be accepted whatever name they carry.
_FORBIDDEN_MAGIC = (
    (b"MZ", "a Windows executable"), (b"\x7fELF", "a Linux executable"), (b"#!", "a script"),
    (b"\xca\xfe\xba\xbe", "a compiled binary"), (b"Rar!", "an archive"), (b"7z\xbc\xaf\x27\x1c", "an archive"),
)


def _looks_like_text(head: bytes) -> bool:
    if head.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf")):
        return True
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as exc:
        if exc.start >= len(head) - 4:       # a multi-byte character cut by the 8 KB boundary
            return True
    controls = sum(1 for b in head if b < 9 or 13 < b < 32)
    return controls <= max(2, len(head) // 50)     # legacy 8-bit text (cp1252) has almost no controls


def check_file_header(filename: Optional[str], head: bytes, *, policy_version: str = "") -> GuardrailDecision:
    suffix = Path(filename or "").suffix.lower()
    for magic, label in _FORBIDDEN_MAGIC:
        if head.startswith(magic):
            return reject(Stage.INGESTION, Reason.FILE_CONTENT_MISMATCH, policy_version=policy_version,
                          extension=suffix, detected=label)
    if suffix in _MAGIC:
        window = head[:1024] if suffix == ".pdf" else head
        if suffix == ".pdf":
            ok = b"%PDF-" in window
        elif suffix == ".bmp":
            ok = head.startswith(b"BM")
        else:
            ok = any(head.startswith(m) for m in _MAGIC[suffix])
        if not ok:
            return reject(Stage.INGESTION, Reason.FILE_CONTENT_MISMATCH, policy_version=policy_version, extension=suffix)
    elif suffix == ".webp":
        if not (head.startswith(b"RIFF") and head[8:12] == b"WEBP"):
            return reject(Stage.INGESTION, Reason.FILE_CONTENT_MISMATCH, policy_version=policy_version, extension=suffix)
    elif suffix in _TEXT:
        if not _looks_like_text(head):
            return reject(Stage.INGESTION, Reason.FILE_CONTENT_MISMATCH, policy_version=policy_version, extension=suffix)
    return allow(Stage.INGESTION, policy_version=policy_version, extension=suffix)


def scan_active_content(filename: Optional[str], content: bytes) -> dict[str, bool]:
    """Markers of content that would be dangerous in a viewer. Names only, never the content."""
    suffix = Path(filename or "").suffix.lower()
    found: dict[str, bool] = {}
    window = content[:_SCAN_BYTES]
    if suffix == ".pdf":
        for marker, label in (
            (b"/JavaScript", "javascript"), (b"/JS ", "javascript"), (b"/Launch", "launch_action"),
            (b"/EmbeddedFile", "embedded_file"), (b"/OpenAction", "open_action"), (b"/Encrypt", "encrypted"),
        ):
            if marker in window:
                found[label] = True
    elif suffix in (".docx", ".xlsx", ".xlsm") and b"vbaProject.bin" in content[-_SCAN_BYTES:] + window:
        found["macros"] = True
    return found
