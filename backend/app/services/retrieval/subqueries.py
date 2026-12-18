"""Breaking one question into the several pieces of evidence it needs.

A comparison needs evidence about EACH thing compared; a compound question needs
an answer to EACH clause. A single search for the whole sentence serves the
loudest part and starves the rest, and the evidence for the starved part is then
simply absent -- the generator cannot cite what was never retrieved.

Three decompositions, all deterministic (no LLM call, so they cost nothing and
can be unit-tested):

  entity     "Compare A, B and C on price"        -> "A price", "B price", "C price"
  clause     "What is X, and what is Y?"          -> "What is X", "what is Y"
  operand    (supplied by the LLM planner)        -> one query per required value

Each piece becomes a `SubQuery`. Retrieval runs once per piece, tags every chunk
with the pieces it answers, and a coverage pass later guarantees the final context
holds at least one chunk for each -- which is what "retrieve evidence for all
required entities" has to mean in practice.

The old splitter handled exactly two subjects and built "{subject} {WHOLE
QUESTION}" -- so the query for subject A still contained subject B's name and
pulled B's chunks back in. Here the other subjects are removed from each
sub-query, and whatever remains (the aspect being compared, and any scoping such
as "in the 2024 pricing sheet") is kept for all of them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.retrieval.query_terms import content_tokens

#: Upper bound on pieces per question. Every piece costs a retrieval (embedding +
#: two index searches) and widens the candidate pool the reranker has to read;
#: more than four is a sign the question should be asked in parts.
MAX_SUBQUERIES = 4

_ARTICLE = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)
_SPLIT_SUBJECTS = re.compile(
    r"\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or|vs\.?|versus)\s+", re.IGNORECASE
)
# Words that mean a segment is part of the question's predicate, not a subject.
_PREDICATE_WORDS = frozenset({
    "differ", "differs", "different", "difference", "differences", "compare", "compares",
    "compared", "comparison", "include", "includes", "cost", "costs", "mean", "means",
    "offer", "offers", "provide", "provides", "support", "supports", "have", "has", "is",
    "are", "was", "were", "do", "does", "did", "should", "would", "could", "can", "will",
    "what", "which", "who", "when", "where", "why", "how",
})
_FRAMING = re.compile(
    r"\b(?:compare|contrast|comparison|difference|differences|differ|differs|different|"
    r"versus|vs\.?|compared|between|both|better|worse|faster|slower|cheaper|larger|smaller|"
    r"higher|lower|which|how|does|do|is|are|what)\b",
    re.IGNORECASE,
)
_LEAD_IN = re.compile(
    r"^\s*((?:in|according to|from|for|using|based on|under|within|per)\s+[^,?]{3,80}?),\s*", re.IGNORECASE
)

# Patterns that expose the subject segment of a comparison, tried in order. Each
# has one named group, S, holding the raw segment (later split on and / or / ,).
_PATTERNS = [
    # "difference between A and B [in ...]"
    re.compile(
        r"\bbetween\s+(?P<S>.+?)(?:\s+(?:in terms of|with respect to|according to|regarding|"
        r"on|in|for|by|when)\b.*)?$", re.IGNORECASE),
    # "compare [the aspect of] A, B and C [on ...]"
    re.compile(
        r"^(?:compare|contrast)\s+(?:the\s+)?(?:(?:(?!and\b|or\b)[A-Za-z\-]+\s+){1,4}?of\s+)?(?P<S>.+?)(?:\s+(?:in terms of|"
        r"with respect to|according to|regarding|on|in|for|by|when)\b.*)?$", re.IGNORECASE),
    # "how do/does A and B differ|compare [in ...]"
    re.compile(
        r"^how\s+(?:do|does|did|is|are)\s+(?P<S>.+?)\s+(?:differ|compare|stack up|perform)\b.*$",
        re.IGNORECASE),
    # "A differ(s) from / compare(s) to|with B [when ...]"
    re.compile(
        r"^(?:how\s+(?:do|does)\s+)?(?P<S>.+?\s+(?:differ|differs|compare|compares)\s+"
        r"(?:from|to|with)\s+.+?)(?:\s+(?:when|in terms of|according to|regarding|in|on|for)\b.*)?$",
        re.IGNORECASE),
    # "which is faster, A or B[, and ...]"
    re.compile(
        r"\bwhich\s+(?:one\s+)?(?:is|are)\s+(?:\w+er|more\s+\w+|less\s+\w+)\s*,?\s*"
        r"(?P<S>[^,?]+?\s+or\s+[^,?]+?)(?:\s*,.*|\?.*)?$", re.IGNORECASE),
    # "A vs B"
    re.compile(r"^(?P<S>.+?\s+(?:vs\.?|versus)\s+.+?)(?:\s+(?:in terms of|on|for)\b.*)?$", re.IGNORECASE),
    # "... supported by both A and B"
    re.compile(r"\bboth\s+(?:the\s+)?(?P<S>.+?)(?:\s+(?:in terms of|according to|regarding|on|in|for|by)\b.*)?$",
               re.IGNORECASE),
]
_SUBJECT_FROM_DIFFER = re.compile(r"\s+(?:differ|differs|compare|compares)\s+(?:from|to|with)\s+", re.IGNORECASE)


@dataclass
class SubQuery:
    text: str                 # what to search for
    label: str                # what it stands for: the entity, clause or operand
    kind: str = "entity"      # entity | clause | operand | document | hop
    meta: dict = field(default_factory=dict)

    def telemetry(self) -> dict:
        return {"query": self.text, "label": self.label, "kind": self.kind}


def _clean_subject(raw: str) -> str:
    s = raw.strip(" ,.:;\"'‘’“”?!()")
    s = _ARTICLE.sub("", s)
    return " ".join(s.split())


def _valid_subject(subject: str) -> bool:
    words = subject.split()
    if not 1 <= len(words) <= 6:
        return False
    return not any(w.lower().strip(",.") in _PREDICATE_WORDS for w in words)


def extract_subjects(query: str, limit: int = MAX_SUBQUERIES) -> list[str]:
    """The things a comparison question compares, in order of appearance.

    Returns [] unless it finds at least two credible subjects: a wrong split
    retrieves confidently for the wrong things, which is worse than not
    splitting. [] is also the signal for the caller to escalate to the LLM
    planner instead of guessing.
    """
    text = (query or "").strip().rstrip("?.! ")
    if not text:
        return []
    text = _LEAD_IN.sub("", text, count=1)

    for pattern in _PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        segment = match.group("S")
        if _SUBJECT_FROM_DIFFER.search(segment):
            parts = _SUBJECT_FROM_DIFFER.split(segment)
        else:
            parts = _SPLIT_SUBJECTS.split(segment)
        subjects: list[str] = []
        for part in parts:
            subject = _clean_subject(part)
            if subject and _valid_subject(subject) and subject.lower() not in {s.lower() for s in subjects}:
                subjects.append(subject)
        if len(subjects) >= 2:
            return subjects[:limit]
    return []


def _remove_phrase(text: str, phrase: str) -> str:
    # Whole-word only: a one-letter subject ("A") must not be cut out of "compare".
    return re.sub(
        rf"(?:(?<!\w)(?:the|a|an)\s+)?(?<!\w){re.escape(phrase)}(?!\w)", " ", text, flags=re.IGNORECASE,
    )


def entity_subqueries(query: str, subjects: list[str]) -> list[SubQuery]:
    """One targeted query per subject.

    The aspect is what is left of the question once every subject and the
    comparison framing are removed -- "supported regions", or "2024 pricing sheet
    included seats monthly price" -- and it is shared by all of them, so each
    sub-query is "<subject> <aspect>" and none mentions another subject.
    """
    subjects = [s for s in subjects if s][:MAX_SUBQUERIES]
    rest = query or ""
    for subject in subjects:
        rest = _remove_phrase(rest, subject)
    rest = _FRAMING.sub(" ", rest)
    rest = re.sub(r"[,;:?!]|\s-\s|\.(?=\s|$)", " ", rest)
    rest = re.sub(
        r"\b(?:and|or|of|the|a|an|on|in|for|by|to|with|from|than|that|its|their|did|was|were|"
        r"according|should|can|will)\b",
        " ", rest, flags=re.IGNORECASE,
    )
    aspect = " ".join(rest.split())
    return [
        SubQuery(text=f"{s} {aspect}".strip(), label=s, kind="entity", meta={"aspect": aspect})
        for s in subjects
    ]


# ", and <question word>" starts a second question. Up to two filler words may sit between the
# "and" and the question word -- ", and roughly how much ...", ", and at what fraction ..." -- which
# the strict form missed (benchmark ml-16, cs-14: the second half was never searched for on its own).
_CLAUSE_FILLER = r"(?:(?:at|in|on|for|to|by|with|of|roughly|approximately|about|around|exactly|also|then)\s+){0,2}"
_CLAUSE_SPLIT = re.compile(
    r"\?\s+(?=\S)|;\s+|,\s+and\s+(?=" + _CLAUSE_FILLER
    + r"(?:what|who|which|when|where|how|why|is|are|does|do|did|can|should)\b)",
    re.IGNORECASE,
)


def clause_subqueries(query: str) -> list[SubQuery]:
    """Split a compound question ("..., and what is ...?") into its clauses.

    A leading scope phrase ("In the 2024 pricing sheet, ...") is carried onto
    every clause. Returns [] unless there are at least two clauses of at least
    three words each, so an ordinary single question is never fragmented.
    """
    text = (query or "").strip()
    if not text:
        return []
    lead = ""
    match = _LEAD_IN.match(text)
    if match:
        lead = match.group(1).strip()
        text = text[match.end():]
    parts = [p.strip(" ?.,;") for p in _CLAUSE_SPLIT.split(text) if p and p.strip(" ?.,;")]
    if len(parts) < 2 or any(len(p.split()) < 3 for p in parts):
        return []
    # A clause that is only function words and a pronoun ("what triggers it in
    # each") cannot be searched for on its own; splitting on it would add noise,
    # not evidence. Every clause needs at least three content words.
    if any(len(content_tokens(p)) < 3 for p in parts):
        return []
    return [
        SubQuery(text=f"{lead} {p}".strip() if lead else p, label=p, kind="clause")
        for p in parts[:MAX_SUBQUERIES]
    ]


def operand_subqueries(query: str, operands: list[str]) -> list[SubQuery]:
    """One query per value a calculation needs ("Q1 revenue", "Q2 revenue"), as the
    planner named them. `query` is accepted for symmetry with the other builders."""
    operands = [o.strip() for o in operands if o and o.strip()][:MAX_SUBQUERIES]
    if len(operands) < 2:
        return []
    return [SubQuery(text=o, label=o, kind="operand") for o in operands]


def plan_subqueries(query: str, plan) -> list[SubQuery]:
    """Choose the decomposition a RetrievalPlan calls for.

    Precedence: operands the planner named, then comparison subjects, then
    sub-questions the planner wrote, then a purely structural clause split. Any
    plan whose decomposition yields fewer than two pieces falls back to []
    (plain retrieval) -- one piece is just the question again.
    """
    if plan is None:
        return []
    operands = list(getattr(plan, "calculation_required_values", None) or [])
    if operands:
        subs = operand_subqueries(query, operands)
        if subs:
            return subs
    entities = list(getattr(plan, "comparison_entities", None) or [])
    if len(entities) >= 2:
        return entity_subqueries(query, entities)
    given = [q for q in (getattr(plan, "sub_queries", None) or []) if q and q.strip()]
    if len(given) >= 2:
        return [SubQuery(text=q.strip(), label=q.strip(), kind="clause") for q in given[:MAX_SUBQUERIES]]
    return clause_subqueries(query)
