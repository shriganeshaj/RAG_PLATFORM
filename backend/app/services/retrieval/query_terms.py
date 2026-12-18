"""Turning a question into a keyword (BM25) query that can find exact things.

The keyword index exists to catch what embeddings are bad at: error codes,
policy numbers, command names, version strings. The query builder that fed it
threw that advantage away in two ways:

  * It OR-ed every word of the question, "what", "is", "the" and "for" included.
    BM25 down-weights common words, but they still match nearly every chunk and
    crowd the rank list with noise; and an upper-case "OR"/"AND"/"NOT" in a
    question became an FTS5 *operator* and could turn the query into a syntax
    error.
  * It split `ERR_KQ_4031` into `err OR kq OR 4031`. A chunk about `ERR_GW_4031`
    shares two of the three tokens and scores almost as well as the one chunk
    that actually contains the code.

So the builder does two things. It drops function words from the OR query, and it
lifts identifier-shaped tokens and quoted spans out as PHRASES. The FTS5
tokenizer splits identically on both sides, so the phrase "err kq 4031" matches
exactly the chunks containing that code, in that order. Those phrase hits are
returned as a separate ranking that fusion weights more heavily than the bag of
words.

Nothing here touches SQL. Callers get strings made only of `\\w` tokens, so no
user text can reach the FTS5 expression grammar.
"""
from __future__ import annotations

import re
from typing import Optional

#: English function words that carry no retrieval signal. Deliberately short and
#: conservative: a word that might be a content word in some corpus ("will",
#: "may", "time") is NOT here.
STOPWORDS = frozenset("""
a an the and or but nor so yet of to in on at by for from with without within into onto over under
about above after before between among through during as than then that this these those it its
is are was were be been being am do does did done doing have has had having can could should would
shall will may might must what which who whom whose when where why how whether if else also very
just only any all each every both either neither some such no not there here their they them he she
his her him we us our you your i me my one ones per via vs versus tell give list show please
""".split())

_TOKEN = re.compile(r"[A-Za-z0-9]+")
_QUOTED = re.compile(r"[\"“”]([^\"“”]{2,80})[\"“”]")
# A whitespace-delimited word containing an internal joiner: ERR_KQ_4031,
# POL-RF-2024-03, kestrelctl.keys, a/b. Trailing sentence punctuation is trimmed
# before this is applied.
_COMPOUND = re.compile(r"^[A-Za-z0-9]+(?:[_\-./][A-Za-z0-9]+)+$")
_PURE_NUMBER = re.compile(r"^\d+(?:[.,]\d+)*%?$")


def fts_tokens(text: str) -> list[str]:
    """Tokens exactly as the FTS5 unicode61 tokenizer sees them (lowercased)."""
    return [t.lower() for t in _TOKEN.findall(text or "")]


def content_tokens(text: str) -> list[str]:
    """`fts_tokens` minus function words. Falls back to every token when the
    question is nothing but function words, so a query is never emptied."""
    tokens = fts_tokens(text)
    kept = [t for t in tokens if t not in STOPWORDS]
    return kept or tokens


def extract_phrases(query: str, limit: int = 4) -> list[str]:
    """Exact-match phrases: identifier-shaped words and quoted spans.

    Each phrase is a space-joined run of FTS tokens with at least two tokens, so
    a lone word is never promoted to a phrase. A plain decimal ("0.40") or a
    percentage is a number, not an identifier, and is skipped.
    """
    phrases: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        tokens = fts_tokens(raw)
        if len(tokens) < 2:
            return
        phrase = " ".join(tokens)
        if phrase not in seen:
            seen.add(phrase)
            phrases.append(phrase)

    for match in _QUOTED.finditer(query or ""):
        add(match.group(1))
    for word in (query or "").split():
        word = word.strip(".,;:!?()[]{}<>'\"’")
        if _COMPOUND.match(word) and not _PURE_NUMBER.match(word):
            add(word)
    return phrases[:limit]


def build_or_query(query: str) -> str:
    """The bag-of-words FTS5 expression: content tokens OR-ed together. Empty
    string when the question has no tokens at all."""
    tokens = content_tokens(query)
    # De-duplicate, preserving order: a repeated term adds nothing to BM25's OR.
    seen: set[str] = set()
    unique = [t for t in tokens if not (t in seen or seen.add(t))]
    return " OR ".join(unique)


def build_phrase_query(phrases: list[str]) -> str:
    """An FTS5 expression matching any of the phrases. Each phrase is quoted;
    the tokens inside are `\\w` only, so there is nothing to escape."""
    return " OR ".join(f'"{p}"' for p in phrases if p)


def identifier_tokens(query: str) -> list[str]:
    """The identifier-shaped words themselves (original casing), for reporting."""
    out = []
    for word in (query or "").split():
        word = word.strip(".,;:!?()[]{}<>'\"’")
        if _COMPOUND.match(word) and not _PURE_NUMBER.match(word):
            out.append(word)
    return out
