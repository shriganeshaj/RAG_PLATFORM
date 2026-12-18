"""
Spelling correction: fix obvious typos in a query before retrieval, without
touching phrasing, acronyms, or proper nouns.

Deliberately narrower than `LLMQueryRewriter` (query_rewriting_enabled): that
step also expands acronyms and adds implied context, which is OFF by default
because it can guess a domain-specific acronym wrong (see rewriter_service.py).
Spelling correction only fixes clear typos and leaves meaning/phrasing
untouched, so it is a much lower-risk transformation and defaults ON.

`SpellCorrector` is a Protocol-shaped class so a non-LLM corrector (a local
dictionary/edit-distance check) could be swapped in. Robustness: any failure
or empty result falls back to the original query, so spell correction never
degrades the request — same pattern as LLMQueryRewriter.

Critical-path cost, and the gate that removes it
------------------------------------------------
This ran an LLM call on EVERY request. Measured live against the deployed
endpoint it cost 900-1380 ms per query — on a request whose whole retrieval
stage is ~165 ms. Paying a second of latency to discover that "What is machine
learning?" contains no typos is exactly the unnecessary critical-path LLM call
§11 rules out.

`looks_misspelled` is a cheap deterministic pre-check that decides whether the
call is worth making. It is deliberately BIASED TOWARDS CALLING: a false
positive costs the call we would have made anyway, while a false negative sends
a genuinely misspelled query to retrieval uncorrected. It only skips when every
token is confidently well-formed.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Optional, Protocol

from app.core.llm_client import chat_completion
from app.core.llm_governor import LLMAdmissionError, deadline_scope
from app.core.logger import get_logger
from app.core.prompts import SPELLCHECK_SYSTEM_PROMPT, SPELLCHECK_TEMPLATE

logger = get_logger(__name__)

SpellCheckFn = Callable[[str], str]

#: Very common English misspellings that are frequent enough in web text to
#: have earned their own BPE token, so the tokenizer test below cannot catch
#: them. Small and closed on purpose — it exists to patch the ONE blind spot in
#: that test, not to be a dictionary.
_COMMON_MISSPELLINGS = frozenset("""
teh adress seperate occured recieve wich thier alot definately accomodate arguement
begining beleive calender cemetary changable collegue commited concious dilemna
enviroment existance foriegn goverment grammer harrass independant occassion
occurence persistant posession publically recomend refered relevent religous
succesful supercede tommorow untill wierd writting
""".split())

#: Domain and product vocabulary that is correctly spelled but rare enough to
#: encode as several BPE tokens. Without this every query about the platform's
#: own subject matter would trigger the call the gate exists to avoid.
_TECHNICAL = frozenset("""
bm25 chroma chunker devops faiss hnsw kubernetes langfuse llm llms mlops multimodal
postgres pydantic pytest rag ragas reranker reranking sqlite tiktoken tokenizer
uvicorn vllm
""".split())

_WORD = re.compile(r"[A-Za-z][A-Za-z'\-]*")
#: Character shapes that essentially never occur in correctly spelled English.
_IMPLAUSIBLE = re.compile(
    r"(.){2,}"                       # three or more identical letters: "aaa"
    r"|^[bcdfghjklmnpqrstvwxz]{4,}"    # four-plus leading consonants: "wrng"
    r"|[bcdfghjklmnpqrstvwxz]{5,}",    # five-plus consonants anywhere
    re.IGNORECASE,
)


def _is_single_token(word: str) -> bool:
    """Whether the tokenizer represents this word as ONE BPE token.

    This is the gate's core signal, and it is a real one rather than a
    dictionary substitute. cl100k_base's vocabulary was learned by frequency
    over a large web corpus, so a correctly-spelled ordinary English word
    usually survives as a single merged token while a typo falls apart into
    sub-word pieces. Measured on 20 correct/typo pairs drawn from this
    platform's own domain:

        correct words encoded as one token:  16/20  (mean 1.30 tokens)
        typos         encoded as one token:   4/20  (mean 2.05 tokens)

    The four single-token typos are all extremely common misspellings, which is
    exactly what `_COMMON_MISSPELLINGS` covers. The four multi-token correct
    words were proper nouns and domain terms, which fall on the safe side —
    they trigger the call rather than skipping it.

    tiktoken is already a dependency (app/core/tokens.py), and the leading
    space matters: BPE vocabularies store most words in their " word" form.
    """
    from app.core.tokens import _get_encoding

    encoding = _get_encoding()
    if encoding is None:
        # No tokenizer (offline first use) means no signal, and no signal means
        # fall back to the unconditional behaviour rather than guessing.
        return False
    return len(encoding.encode(" " + word, disallowed_special=())) == 1


def looks_misspelled(query: str, known_word: Optional[Callable[[str], bool]] = None) -> bool:
    """Whether an LLM spelling pass is worth its ~1s on this query.

    True when ANY token is not confidently well-formed. The asymmetry is
    deliberate: skipping a needed correction degrades retrieval for that query,
    whereas an unnecessary call only costs the latency the old unconditional
    behaviour paid on every request anyway.

    Tokens that are NOT evidence of a typo:
      * anything containing a digit, or written in caps/CamelCase — an
        identifier, acronym, model name or version, which the spell-check
        prompt is explicitly told to leave alone
      * a short token (<= 3 letters), too small to judge
      * a known technical term
      * a word the tokenizer represents as a single BPE token
      * a word `known_word` recognises -- in the chat path, one that occurs in the
        searched collection's own keyword index (scoped to what the caller may read).
        A word the documents themselves contain cannot be corrected into a better
        search term, and typos almost never occur verbatim in the corpus. Measured on
        the 86-question benchmark (no typos in it): the BPE test alone sent 20 queries
        to the LLM, at ~3.4 s each.
    """
    text = (query or "").strip()
    if not text:
        return False
    for token in _WORD.findall(text):
        lowered = token.lower().strip("'-")
        if lowered in _COMMON_MISSPELLINGS:
            return True
        if len(lowered) <= 3:
            continue
        # Proper nouns, acronyms and identifiers: the corrector is instructed
        # not to touch these, so their unfamiliarity is not a reason to call it.
        if token[0].isupper() or token.isupper() or any(c.isdigit() for c in token):
            continue
        if lowered in _TECHNICAL:
            continue
        if _IMPLAUSIBLE.search(lowered):
            return True
        if not _is_single_token(lowered):
            if known_word is not None and _known(known_word, lowered):
                continue
            return True
    return False


def _known(known_word: Callable[[str], bool], word: str) -> bool:
    """A failed lookup is "not known": the gate then calls the LLM, as before."""
    try:
        return bool(known_word(word))
    except Exception:  # noqa: BLE001
        logger.debug("known_word lookup failed for %r", word, exc_info=True)
        return False


class SpellCorrector:
    """LLM-based spelling correction. `correct_fn` is injectable for testing."""

    def __init__(self, correct_fn: Optional[SpellCheckFn] = None, settings=None):
        self._correct_fn = correct_fn or self._llm_correct
        self.settings = settings
        # Set by every `correct()` call so the caller can record on the span
        # whether the LLM was actually invoked — a stage that usually costs
        # 0 ms and occasionally 1.2 s is unreadable in aggregate without it.
        self.last_call_skipped = False

    def correct(self, query: str, known_word: Optional[Callable[[str], bool]] = None) -> str:
        self.last_call_skipped = False
        if not query or not query.strip():
            return query
        if self._gate_enabled() and not looks_misspelled(query, known_word):
            self.last_call_skipped = True
            logger.debug("Spell check skipped: no suspicious token in %r.", query)
            return query
        try:
            # A typo fix is worth a second, not a full model round-trip: the call has its own short
            # deadline, and on timeout / overload the ORIGINAL query is searched (retrieval's lexical
            # side tolerates most typos). Without it a single suspicious token cost 10-18 s on a loaded
            # endpoint, on the critical path of every such request.
            with deadline_scope(self._timeout_seconds()):
                corrected = self._correct_fn(query)
        except Exception as exc:
            self.last_call_skipped = isinstance(exc, LLMAdmissionError)
            logger.warning("Spell correction not applied (%s); using original query.", type(exc).__name__)
            logger.debug("spell-correction failure detail", exc_info=True)
            return query
        corrected = (corrected or "").strip()
        if not corrected:
            return query
        if corrected != query:
            logger.debug("Query spell-corrected: %r -> %r", query, corrected)
        return corrected

    def _timeout_seconds(self) -> Optional[float]:
        settings = self.settings
        if settings is None:
            from app.core.config import get_settings

            settings = self.settings = get_settings()
        ms = float(getattr(settings, "spell_correction_timeout_ms", 2500) or 0)
        return ms / 1000.0 if ms > 0 else None

    def _gate_enabled(self) -> bool:
        """Whether the cheap pre-check may skip the LLM call.

        Configurable so a corpus with heavy OCR noise or unusual vocabulary can
        force the unconditional behaviour back on, and so the optimisation can
        be A/B measured rather than assumed.
        """
        settings = self.settings
        if settings is None:
            from app.core.config import get_settings

            settings = self.settings = get_settings()
        return bool(getattr(settings, "spell_correction_gate_enabled", True))

    def _llm_correct(self, query: str) -> str:
        prompt = SPELLCHECK_TEMPLATE.format(query=query)
        raw = chat_completion(
            messages=[
                {"role": "system", "content": SPELLCHECK_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=200,
        )
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("Spell-check response contained no JSON object.")
        data = json.loads(match.group(0))
        corrected = data.get("corrected_query")
        if not isinstance(corrected, str):
            raise ValueError("Spell-check JSON missing a 'corrected_query' string.")
        return corrected


_spell_corrector: Optional[SpellCorrector] = None


def get_spell_corrector() -> SpellCorrector:
    global _spell_corrector
    if _spell_corrector is None:
        _spell_corrector = SpellCorrector()
    return _spell_corrector
