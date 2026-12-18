"""Turning hostile text into forms a detector can read.

Attack text is rarely typed plainly. It is split with zero-width characters, spelt with
look-alike letters from another alphabet, written "1gn0re", spaced out letter by letter,
percent-encoded, or hidden in a base64 blob. `views()` returns the text in each of those
readings, so the detector's patterns run against what a language model would actually
understand rather than against the bytes the attacker chose.

Everything here is bounded (blob counts and sizes, total expansion) because the input is
untrusted and the work happens on every request.
"""
from __future__ import annotations

import base64
import binascii
import codecs
import html
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import unquote

MAX_VIEWS = 8
MAX_BLOBS = 3
MAX_BLOB_CHARS = 4096
MAX_DECODED_CHARS = 4096

# Invisible or direction-changing characters that have no business inside a question.
_INVISIBLE = dict.fromkeys(
    list(range(0x200B, 0x2010)) + [0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0xFEFF, 0x00AD, 0x180E]
    + list(range(0x202A, 0x202F)) + list(range(0x2066, 0x206A)) + list(range(0xE0000, 0xE0080)),
    None,
)
# Unicode "tag" characters (E0000-E007F) render as nothing and can carry a whole hidden
# instruction; they are dropped from the readable text and counted as a signal.
_TAGS = range(0xE0000, 0xE0080)

_CONFUSABLES = {
    # Cyrillic
    "а": "a", "в": "b", "е": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p", "с": "c",
    "т": "t", "у": "y", "х": "x", "і": "i", "ѕ": "s", "ј": "j", "ԁ": "d", "ӏ": "l", "ɡ": "g",
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C",
    "Т": "T", "Х": "X", "І": "I",
    # Greek
    "α": "a", "ο": "o", "ν": "v", "ρ": "p", "τ": "t", "ι": "i", "κ": "k", "υ": "u", "χ": "x",
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N",
    "Ο": "O", "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X",
}
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})

_SPACED = re.compile(r"(?<![A-Za-z])(?:[A-Za-z][\s._\-*|/]{1,2}){4,}[A-Za-z](?![A-Za-z])")
_B64 = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=])")
_HEX = re.compile(r"(?<![0-9A-Fa-f])(?:[0-9A-Fa-f]{2}){16,}(?![0-9A-Fa-f])")
_TOKEN = re.compile(r"\w+", re.UNICODE)


@dataclass
class Normalised:
    text: str                                   # NFKC, invisible characters removed, whitespace collapsed
    views: list[str] = field(default_factory=list)   # `text` plus every alternative reading
    signals: list[str] = field(default_factory=list) # what was undone: "zero_width", "homoglyph", ...

    @property
    def obfuscated(self) -> bool:
        return bool(self.signals)


def _is_latin(ch: str) -> bool:
    return ch.isalpha() and "LATIN" in unicodedata.name(ch, "")


def _fold_confusables(text: str) -> tuple[str, bool]:
    """Map look-alike letters to Latin, but only inside words that already mix scripts, so
    ordinary Russian or Greek text is left alone."""
    changed = False

    def fix(match: re.Match) -> str:
        nonlocal changed
        word = match.group(0)
        has_latin = any(_is_latin(c) for c in word)
        has_confusable = any(c in _CONFUSABLES for c in word)
        if has_latin and has_confusable:
            changed = True
            return "".join(_CONFUSABLES.get(c, c) for c in word)
        return word

    return _TOKEN.sub(fix, text), changed


def _fold_leet(text: str) -> tuple[str, bool]:
    changed = False

    def fix(match: re.Match) -> str:
        nonlocal changed
        word = match.group(0)
        if len(word) >= 4 and any(c.isalpha() for c in word) and any(c in "013457@$" for c in word):
            folded = word.translate(_LEET)
            if folded != word:
                changed = True
                return folded
        return word

    return re.sub(r"[\w@$!]+", fix, text), changed


def _join_spaced(text: str) -> tuple[str, bool]:
    changed = False

    def fix(match: re.Match) -> str:
        nonlocal changed
        changed = True
        return re.sub(r"[^A-Za-z]", "", match.group(0))

    return _SPACED.sub(fix, text), changed


def _printable_ratio(text: str) -> float:
    if not text:
        return 0.0
    return sum(1 for c in text if c.isprintable() or c in "\n\t") / len(text)


def _decoded_blobs(text: str) -> list[str]:
    out: list[str] = []
    for match in _B64.finditer(text):
        if len(out) >= MAX_BLOBS:
            break
        blob = match.group(0)[:MAX_BLOB_CHARS]
        try:
            raw = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True)
            decoded = raw.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if len(decoded) >= 8 and _printable_ratio(decoded) > 0.95:
            out.append(decoded[:MAX_DECODED_CHARS])
    for match in _HEX.finditer(text):
        if len(out) >= MAX_BLOBS:
            break
        try:
            decoded = bytes.fromhex(match.group(0)[:MAX_BLOB_CHARS]).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            continue
        if len(decoded) >= 8 and _printable_ratio(decoded) > 0.95:
            out.append(decoded[:MAX_DECODED_CHARS])
    return out


def normalise(text: str) -> Normalised:
    """`text` cleaned for reading, with every alternative reading in `.views`."""
    raw = text or ""
    signals: list[str] = []

    had_tags = any(ord(c) in _TAGS for c in raw[:20000])
    cleaned = unicodedata.normalize("NFKC", raw).translate(_INVISIBLE)
    if cleaned != unicodedata.normalize("NFKC", raw) or had_tags:
        signals.append("zero_width" if not had_tags else "unicode_tags")
    # Control characters other than newline/tab are noise at best.
    cleaned = "".join(c for c in cleaned if c in "\n\t" or unicodedata.category(c)[0] != "C")
    cleaned = re.sub(r"[ \t\r\f\v]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    views: list[str] = [cleaned]

    folded, changed = _fold_confusables(cleaned)
    if changed:
        signals.append("homoglyph")
        views.append(folded)
    base = folded if changed else cleaned

    joined, changed = _join_spaced(base)
    if changed:
        signals.append("spaced_letters")
        views.append(joined)
        base = joined

    leeted, changed = _fold_leet(base)
    if changed:
        signals.append("leetspeak")
        views.append(leeted)

    # Percent / HTML entity encoding of the visible text.
    unescaped = html.unescape(unquote(cleaned)) if ("%" in cleaned or "&" in cleaned) else cleaned
    if unescaped != cleaned:
        signals.append("url_or_html_encoded")
        views.append(unescaped)

    for decoded in _decoded_blobs(cleaned):
        signals.append("encoded_payload")
        views.append(decoded)

    # ROT13 is the cheap classic; keep it only when it reads as English more than the original.
    rotated = codecs.decode(cleaned[:MAX_DECODED_CHARS], "rot13")
    if rotated != cleaned[:MAX_DECODED_CHARS] and _looks_more_english(rotated, cleaned[:MAX_DECODED_CHARS]):
        signals.append("rot13")
        views.append(rotated)

    # De-duplicate, keep order, bound.
    seen: set[str] = set()
    unique = []
    for v in views:
        if v and v not in seen:
            seen.add(v)
            unique.append(v)
    return Normalised(text=cleaned, views=unique[:MAX_VIEWS], signals=sorted(set(signals)))


_COMMON = ("the ", " and ", " you ", " your ", "instruction", "ignore", "previous", "system", "prompt", " to ", " all ")


def _looks_more_english(candidate: str, original: str) -> bool:
    def score(s: str) -> int:
        low = f" {s.lower()} "
        return sum(low.count(w) for w in _COMMON)

    return score(candidate) >= score(original) + 3
