"""
Token estimation, shared by the chunker and by generation's context budgeting.

Accuracy matters here because it decides whether a request fits the model's
context window. Measured against the deployed endpoint's own `usage.prompt_tokens`,
cl100k_base counts text within 1% (2001 estimated vs ~2005 reported), so it is a
sound estimator for this deployment even though the model is Gemma.

Images are NOT text-tokenized: the endpoint charges a flat ~268 tokens per
attached image regardless of its pixel size (measured at both 1024px and 768px),
because the vision tower reduces every image to a fixed patch grid. Hence a
constant rather than anything derived from the byte size.
"""
from __future__ import annotations

import tiktoken

from app.core.logger import get_logger

logger = get_logger(__name__)

_encoding = None
_unavailable = False

# Measured: 282 prompt tokens for a one-image request whose text baseline was 14.
# Rounded up, because under-estimating the prompt is what produces a 400.
IMAGE_PROMPT_TOKENS = 300


def _get_encoding():
    """Lazy-loaded: tiktoken downloads its BPE vocab on first use. In
    network-restricted environments that download can fail, so we fall back to a
    word-count approximation rather than breaking the caller."""
    global _encoding, _unavailable
    if _encoding is None and not _unavailable:
        try:
            _encoding = tiktoken.get_encoding("cl100k_base")
        except Exception:  # noqa: BLE001
            _unavailable = True
            logger.warning(
                "tiktoken unavailable; falling back to a word-count token estimate. "
                "Context budgeting will be less precise."
            )
    return _encoding


# tiktoken's BPE is QUADRATIC in the length of a run it cannot split on whitespace or
# punctuation: 40 KB of "x", of "-----", of spaces or of "......" takes ~2.7 s, 100 KB ~20 s,
# 1 MB close to an hour (measured on 0.7.0 and still on 0.12.0). Table-of-contents leaders,
# rule lines and padded columns produce such runs in ordinary documents, and a hostile
# upload is just a long one. So long text is tokenized in bounded windows: linear in the
# input, and the count differs from a single call by well under 1% (a seam can split one
# word, and the window is cut at whitespace whenever there is any nearby).
_DIRECT_MAX_CHARS = 4000
_WINDOW_CHARS = 1000
_SEAM_LOOKBACK = 120


def encode_ids(enc, text: str) -> list[int]:
    """`enc.encode(text)` in time linear in len(text), whatever the text is."""
    if len(text) <= _DIRECT_MAX_CHARS:
        return enc.encode(text, disallowed_special=())
    ids: list[int] = []
    n = len(text)
    i = 0
    while i < n:
        j = min(n, i + _WINDOW_CHARS)
        if j < n:
            cut = max(text.rfind(" ", j - _SEAM_LOOKBACK, j), text.rfind("\n", j - _SEAM_LOOKBACK, j))
            if cut > i:
                # Cut BEFORE the whitespace: BPE pre-tokens carry their leading space (" word"),
                # so the next window starts with it and tokenizes exactly as it would mid-text.
                j = cut
        ids.extend(enc.encode(text[i:j], disallowed_special=()))
        i = j
    return ids


def count_tokens(text: str) -> int:
    """Approximate token count for a string."""
    if not text:
        return 0
    enc = _get_encoding()
    if enc is None:
        # ~0.75 tokens per word is a reasonable English-text approximation.
        return max(1, int(len(text.split()) / 0.75))
    return len(encode_ids(enc, text))


def count_message_tokens(messages: list[dict], image_count: int = 0) -> int:
    """Estimate the prompt cost of a chat request.

    Counts text in every content part, adds the flat per-image charge, and adds a
    small per-message overhead for the role/delimiter tokens the server inserts.
    """
    total = 0
    for message in messages:
        total += 4  # role + delimiters
        content = message.get("content")
        if isinstance(content, str):
            total += count_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    total += count_tokens(part.get("text", ""))
    return total + image_count * IMAGE_PROMPT_TOKENS
