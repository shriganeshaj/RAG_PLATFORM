"""
Deterministic query classification — the fast path's gatekeeper.

The platform already had an LLM-based `RetrievalPlanner`, which is accurate but
costs a full generation round-trip on EVERY request. Paying that to discover
that "what is the refund window?" is a plain fact lookup is exactly the
"unnecessary LLM call on the critical path" this pipeline has to avoid.

So classification happens in two tiers:

    query ─> QueryClassifier (regex/keyword, ~0 ms)
               │
               ├─ SIMPLE / FACT_LOOKUP / SUMMARIZATION ─> plan directly, no LLM
               │
               └─ COMPLEX / COMPARISON / MULTI_HOP / AMBIGUOUS
                          └─> RetrievalPlanner (LLM) only for these

The classifier is never allowed to make a query CHEAPER than the caller asked
for by accident: `needs_llm_plan` errs towards escalating. A misclassified
complex query that gets the simple path still retrieves — it just retrieves
without decomposition — whereas a simple query routed to the expensive path
costs a second or more for nothing, on every single request.

Rule-based on purpose, and for the same reasons `query_understanding.py` is:
this runs on the hot path of every query, the vocabulary is small and closed,
and an LLM guess here would silently reshape retrieval for the whole request.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from app.core.config import get_settings
from app.core.logger import get_logger
from app.models.schemas import NodeType, RetrievalPlan, RetrievalRoutingStrategy, TaskType
from app.services.retrieval.query_understanding import understand
from app.services.retrieval.subqueries import MAX_SUBQUERIES, extract_subjects

logger = get_logger(__name__)


class QueryClass(str, Enum):
    """The §9 taxonomy. Distinct from `TaskType` (which describes the ANSWER's
    shape and is consumed by generation); this describes how much RETRIEVAL
    machinery the question justifies. `to_task_type` maps between them so the
    existing AnswerPlan/RetrievalPlan plumbing is reused rather than duplicated."""

    SIMPLE = "simple"
    FACT_LOOKUP = "fact_lookup"
    SUMMARIZATION = "summarization"
    COMPARISON = "comparison"
    MULTI_HOP = "multi_hop"
    COMPLEX = "complex"
    CROSS_DOCUMENT = "cross_document"
    CALCULATION = "calculation"

    def to_task_type(self) -> TaskType:
        return {
            QueryClass.SIMPLE: TaskType.FACT_LOOKUP,
            QueryClass.FACT_LOOKUP: TaskType.FACT_LOOKUP,
            QueryClass.SUMMARIZATION: TaskType.SUMMARY,
            QueryClass.COMPARISON: TaskType.COMPARISON,
            QueryClass.MULTI_HOP: TaskType.MULTI_HOP,
            QueryClass.COMPLEX: TaskType.SYNTHESIS,
            QueryClass.CROSS_DOCUMENT: TaskType.SYNTHESIS,
            QueryClass.CALCULATION: TaskType.CALCULATION,
        }[self]


# ── Signals ─────────────────────────────────────────────────────────────────
# Word-boundary matched so "differentiate" does not read as "difference" and
# "however" does not read as "how".

_COMPARISON = re.compile(
    r"\b(compare|comparison|compared|versus|vs\.?|difference|differences|differ|"
    r"contrast|better|worse|cheaper|faster|slower|pros and cons|"
    r"advantages? and disadvantages?|which (?:one )?(?:is|are|should))\b",
    re.IGNORECASE,
)

_SUMMARIZATION = re.compile(
    r"\b(summar(?:y|ise|ize|ising|izing)|overview|tl;?dr|recap|"
    r"key (?:points|takeaways|findings)|main (?:points|ideas|themes)|"
    r"what is this (?:document|paper|report) about|outline)\b",
    re.IGNORECASE,
)

# Chained reasoning: the answer to one question is the input to the next.
_MULTI_HOP = re.compile(
    r"\b(and then|after (?:that|which)|based on (?:the|that|which)|"
    r"who (?:also|else)|which of (?:them|those)|"
    r"(?:the|that) same (?:person|company|author|team)|"
    r"led to|resulted in|because of (?:which|that))\b",
    re.IGNORECASE,
)

# Questions whose answer must be assembled from several documents: "both", "each
# of the", "across", "every document", "which documents".
_CROSS_DOCUMENT = re.compile(
    r"\b(both|each of (?:the|these|those)|across (?:the |all )?(?:documents?|reports?|policies|sheets?|files?|products?)|"
    r"in (?:every|each|all) (?:document|report|policy|sheet|file)|"
    r"which (?:documents?|reports?|policies|sheets?|files?)|all (?:the )?(?:documents|reports|policies|sheets|files))\b",
    re.IGNORECASE,
)

# A number that has to be derived rather than read: a difference, a ratio, a
# percentage, "how much more", a per-unit figure, a charge computed from usage.
_CALCULATION = re.compile(
    r"\b(how much (?:more|less|higher|lower|cheaper)|percent(?:age)?|\d+\s*%|total (?:cost|price|charge)|"
    r"(?:sum|average|mean|ratio|difference) (?:of|between)|per (?:seat|user|unit|month|call|gb)|"
    r"effective (?:price|cost)|overage charge|in (?:hours|minutes|days) ?\?|how (?:much|many) (?:would|will|does|did) .* (?:cost|pay|charge))\b",
    re.IGNORECASE,
)

# A question that names a single concrete attribute has a single concrete
# answer — the cheapest possible path.
_FACT_LOOKUP = re.compile(
    r"^\s*(who|what|when|where|which|how (?:much|many|long|old|often))\b",
    re.IGNORECASE,
)

_EXPLANATORY = re.compile(
    r"\b(why|explain|how does|how do|how is|how are|walk me through|"
    r"in detail|elaborate|reasoning|rationale|implications?|analy[sz]e)\b",
    re.IGNORECASE,
)

# Coordinating structure: several questions in one, or several clauses that
# each need their own evidence.
_MULTI_CLAUSE = re.compile(r"[;?].+\S|\band\b.*\band\b", re.IGNORECASE)

# A subordinate clause modifying the thing being asked about — "the team THAT
# BUILT it", "the policy THAT COVERS refunds". The subject has to be identified
# before the question can be answered, so the question is not the flat fact
# lookup its opening word suggests.
#
# This deliberately over-escalates: "what is the policy that covers refunds?"
# is arguably a plain lookup and will still be routed as COMPLEX. That is the
# cheap direction to be wrong in — an over-escalated query costs one planner
# call, an under-escalated one costs a wrong answer — and it is the bias this
# module's docstring commits to.
#
# The leading `\w+\s+` is load-bearing: it requires a noun for the clause to
# attach to. Without it, "Who signed the agreement?" matches on its own
# interrogative "who" and a plain fact lookup gets routed to the expensive path
# — the exact over-escalation this rule is otherwise careful to bound.
_RELATIVE_CLAUSE = re.compile(
    r"\w+\s+(?:that|which|who|whose)\s+"
    r"(?:\w+(?:ed|es|s)\b|is|are|was|were|has|have|had|can|will|led|built|made|wrote|holds)",
    re.IGNORECASE,
)


@dataclass
class QueryClassification:
    """The routing decision for one query."""

    query_class: QueryClass
    # Why it fired — surfaced in traces, so a surprising route is explainable.
    reason: str = ""
    # Sub-questions a decomposing retriever should answer independently. Only
    # populated for COMPARISON, where the split is derivable without an LLM.
    subjects: list[str] = field(default_factory=list)
    # The answer is probably read off a table (query_understanding's numeric /
    # table vocabulary): retrieval adds a table-only search so a grid of numbers
    # is not outranked by prose that merely mentions them.
    wants_tables: bool = False

    @property
    def is_simple(self) -> bool:
        return self.query_class in (QueryClass.SIMPLE, QueryClass.FACT_LOOKUP)

    @property
    def needs_decomposition(self) -> bool:
        return self.query_class in (QueryClass.COMPARISON, QueryClass.MULTI_HOP)

    def to_plan(self) -> RetrievalPlan:
        """A RetrievalPlan derived without any LLM call.

        Only DUAL_ENTITY is emitted as a non-standard strategy, because it is
        the only routing decision this classifier can make soundly on its own:
        the comparison subjects are extractable from the query's own surface
        structure. MULTI_HOP needs a second query written from hop-1 evidence,
        which is genuinely a generation task — see `needs_llm_plan`.
        """
        strategy = RetrievalRoutingStrategy.STANDARD
        if self.query_class == QueryClass.COMPARISON and len(self.subjects) >= 2:
            # "dual_entity" is the historical name; it covers 2..MAX_SUBQUERIES subjects.
            strategy = RetrievalRoutingStrategy.DUAL_ENTITY
        elif self.query_class == QueryClass.CROSS_DOCUMENT:
            strategy = RetrievalRoutingStrategy.CROSS_DOCUMENT
        elif self.query_class == QueryClass.CALCULATION:
            strategy = RetrievalRoutingStrategy.CALCULATION
        elif self.wants_tables:
            strategy = RetrievalRoutingStrategy.TABLE_ANALYSIS
        return RetrievalPlan(
            task_type=self.query_class.to_task_type(),
            retrieval_strategy=strategy,
            requires_multi_hop=self.query_class == QueryClass.MULTI_HOP,
            requires_calculation=self.query_class == QueryClass.CALCULATION,
            requires_document_summary=self.query_class == QueryClass.SUMMARIZATION,
            comparison_entities=self.subjects[:MAX_SUBQUERIES],
            wants_tables=self.wants_tables,
        )

    def telemetry(self) -> dict:
        return {
            "query_class": self.query_class.value,
            "reason": self.reason,
            "subject_count": len(self.subjects),
        }


class QueryClassifier:
    def __init__(self, settings=None):
        self.settings = settings or get_settings()

    def classify(self, query: str) -> QueryClassification:
        result = self._classify(query)
        # Whether the answer likely lives in a table is independent of the
        # question's shape ("how many seats does Business include?" is a fact
        # lookup AND a table read), so it is set for every class but summaries.
        if query and result.query_class != QueryClass.SUMMARIZATION and not result.wants_tables:
            result.wants_tables = NodeType.TABLE in understand(query).preferred_modalities
        return result

    def _classify(self, query: str) -> QueryClassification:
        text = (query or "").strip()
        if not text:
            return QueryClassification(QueryClass.SIMPLE, reason="empty query")

        # Order matters: the most structurally specific signal wins, because a
        # comparison is also a "what" question and a multi-hop question is also
        # complex. Checking cheapest-signal-first would flatten all three onto
        # the fast path.
        if _COMPARISON.search(text):
            subjects = extract_comparison_subjects(text)
            return QueryClassification(
                QueryClass.COMPARISON,
                reason="comparison vocabulary",
                subjects=subjects,
            )
        if _CROSS_DOCUMENT.search(text):
            return QueryClassification(
                QueryClass.CROSS_DOCUMENT, reason="cross-document vocabulary",
                subjects=extract_comparison_subjects(text),
            )
        if _CALCULATION.search(text):
            return QueryClassification(
                QueryClass.CALCULATION, reason="derived-number vocabulary", wants_tables=True,
            )
        if _MULTI_HOP.search(text):
            return QueryClassification(QueryClass.MULTI_HOP, reason="chained-reference vocabulary")
        if _SUMMARIZATION.search(text):
            return QueryClassification(QueryClass.SUMMARIZATION, reason="summarization vocabulary")
        if _EXPLANATORY.search(text):
            return QueryClassification(QueryClass.COMPLEX, reason="explanatory vocabulary")
        if _MULTI_CLAUSE.search(text) and len(text.split()) > 12:
            return QueryClassification(QueryClass.COMPLEX, reason="multi-clause question")
        if _RELATIVE_CLAUSE.search(text):
            return QueryClassification(
                QueryClass.COMPLEX, reason="subject qualified by a subordinate clause"
            )
        if _FACT_LOOKUP.match(text) and len(text.split()) <= 16:
            return QueryClassification(QueryClass.FACT_LOOKUP, reason="short interrogative")
        return QueryClassification(QueryClass.SIMPLE, reason="no complexity signal")

    # -- Routing decisions --------------------------------------------------

    def needs_llm_plan(self, classification: QueryClassification) -> bool:
        """Whether the expensive LLM RetrievalPlanner should run at all.

        MULTI_HOP and COMPLEX genuinely need it: the first because hop 2's
        query has to be written from hop 1's evidence, the second because the
        classifier has decided the question is beyond what regexes can route.
        COMPARISON only needs it when subject extraction failed — with two
        subjects in hand, `to_plan()` already produces the same DUAL_ENTITY
        plan the LLM would.
        """
        if classification.query_class in (QueryClass.MULTI_HOP, QueryClass.COMPLEX):
            return True
        if classification.query_class == QueryClass.COMPARISON:
            return len(classification.subjects) < 2
        return False

    def needs_query_rewrite(self, classification: QueryClassification) -> bool:
        """Whether to pay for LLM query rewriting. Simple queries never do —
        §11's requirement that the fast path stays fast."""
        allowed = getattr(self.settings, "query_rewrite_class_list", None)
        if allowed is None:
            allowed = ["complex", "multi_hop", "comparison"]
        return classification.query_class.value in allowed


# ── Comparison subject extraction ───────────────────────────────────────────

_SPLIT = re.compile(
    r"\s+(?:versus|vs\.?|compared (?:to|with)|against|or)\s+|\s+and\s+", re.IGNORECASE
)
_LEADING_NOISE = re.compile(
    r"^(?:compare|contrast|what(?:'s| is| are)?(?: the)?"
    r"(?: differences?| difference| comparison)?(?: between)?|"
    r"how (?:do|does|is|are)|which (?:is|are|one))\s+",
    re.IGNORECASE,
)
_TRAILING_NOISE = re.compile(
    r"\s+(?:in terms of|with respect to|regarding|based on|for|on)\s+.*$", re.IGNORECASE
)
_STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "of", "in", "on", "to",
    "it", "they", "them", "this", "that", "these", "those", "better", "worse",
    "difference", "differences", "comparison", "pros", "cons", "advantages",
    "disadvantages",
}


def extract_comparison_subjects(query: str) -> list[str]:
    """Pull the (up to two) things a comparison question is comparing.

    Purely surface-structural — it splits on the connective the question itself
    used and strips the framing. Returns [] when it cannot find two credible
    subjects, which is the signal for `needs_llm_plan` to escalate rather than
    guess. Guessing here would be worse than escalating: DUAL_ENTITY retrieval
    built on wrong subjects retrieves confidently for the wrong things.
    """
    text = (query or "").strip().rstrip("?.!")
    if not text:
        return []
    # Structural extraction only. The looser split-on-"and"/"or" heuristic this
    # used to fall back to produced confident nonsense for questions that merely
    # contain a comparison word ("market share ... compared to its competitors"),
    # and wrong subjects make retrieval search for the wrong things. [] sends the
    # question to the LLM planner (or plain retrieval) instead.
    return extract_subjects(text)


_classifier: Optional[QueryClassifier] = None


def get_query_classifier() -> QueryClassifier:
    global _classifier
    if _classifier is None:
        _classifier = QueryClassifier()
    return _classifier
