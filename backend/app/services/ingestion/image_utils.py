"""
Image helpers shared by the parsers, the vision stage, and multimodal
generation: normalize to a sane size/format, and encode as the data URI the
OpenAI-compatible chat endpoint expects.

Kept separate from the parsers so the vision service and the generation
service can reuse the exact same encoding without importing PDF machinery.
"""
from __future__ import annotations

import base64
import io
from typing import Optional

from PIL import Image

from app.core.logger import get_logger

logger = get_logger(__name__)

# Pillow's decompression-bomb guard WARNS above MAX_IMAGE_PIXELS and only RAISES
# above twice that, so a ceiling of 300M let a ~600 MP image (several GB once
# decoded and converted) through. Rendered PDF pages are legitimately large, but
# parsers.py scales their DPI to stay under MAX_DECODE_PIXELS, so this can be much
# lower: the same figure bounds both decode paths.
MAX_DECODE_PIXELS = 100_000_000
Image.MAX_IMAGE_PIXELS = MAX_DECODE_PIXELS


def normalize_image(
    data: bytes, max_edge: int = 1024, fmt: str = "PNG"
) -> Optional[bytes]:
    """Downscale to `max_edge` on the longest side and re-encode.

    Returns None if the bytes are not a decodable image. Downscaling is the
    single biggest lever on both disk usage and vision-token cost, and 1024px
    still preserves axis labels and legends on a typical chart.
    """
    try:
        with Image.open(io.BytesIO(data)) as img:
            # The header is parsed by now; refuse BEFORE decoding the pixels.
            if img.width * img.height > MAX_DECODE_PIXELS:
                logger.warning(
                    "Refusing to decode a %dx%d image (over %d MP).",
                    img.width, img.height, MAX_DECODE_PIXELS // 1_000_000,
                )
                return None
            img.load()
            # Flatten alpha/palette onto white — a transparent chart rendered on
            # a dark viewer background is unreadable, and JPEG has no alpha.
            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[-1])
                img = canvas
            elif img.mode != "RGB":
                img = img.convert("RGB")

            longest = max(img.size)
            if longest > max_edge:
                scale = max_edge / float(longest)
                new_size = (max(1, int(img.width * scale)), max(1, int(img.height * scale)))
                img = img.resize(new_size, Image.LANCZOS)

            buf = io.BytesIO()
            img.save(buf, format=fmt, optimize=True)
            return buf.getvalue()
    except Exception as exc:  # noqa: BLE001 — a bad image must not fail ingestion
        logger.debug("Could not normalize image (%s bytes): %s", len(data), exc)
        return None


def encode_image_bytes(data: bytes, mime: str = "image/png") -> str:
    """Base64 data URI, the form the chat endpoint's `image_url` part expects."""
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def image_content_part(data: bytes, mime: str = "image/png") -> dict:
    """One OpenAI-style multimodal content part carrying an image."""
    return {"type": "image_url", "image_url": {"url": encode_image_bytes(data, mime)}}


def is_blank(data: bytes, std_threshold: float = 3.0) -> bool:
    """True for an essentially uniform image — a blank crop, a solid fill, a
    page-background rectangle. These are pure noise in an index and would each
    burn a vision call, so parsers drop them.
    """
    try:
        with Image.open(io.BytesIO(data)) as img:
            small = img.convert("L").resize((32, 32), Image.BILINEAR)
            pixels = list(small.getdata())
        mean = sum(pixels) / len(pixels)
        variance = sum((p - mean) ** 2 for p in pixels) / len(pixels)
        return (variance ** 0.5) < std_threshold
    except Exception:  # noqa: BLE001
        return False


def mime_for_extension(ext: str) -> str:
    ext = (ext or "").lower().lstrip(".")
    return {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "gif": "image/gif",
        "webp": "image/webp",
        "bmp": "image/bmp",
        "tif": "image/tiff",
        "tiff": "image/tiff",
    }.get(ext, "image/png")
