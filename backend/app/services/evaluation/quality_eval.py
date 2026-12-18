"""End-to-end quality scoring for retrieval and grounded answering.

Everything here is deterministic and model-free: no LLM judge decides whether a
chunk is relevant or an answer is right. That is deliberate. The platform's own
in-house judges (faithfulness, answer relevance) are the same Gemma endpoint
that wrote the answer, so they are reported alongside these numbers but never
substituted for them.

Relevance is ANCHOR-based. A benchmark fact names a document and a list of
strings that must all appear in a chunk for that chunk to count as evidence for
the fact. Chunk ids change on every re-ingestion and every chunker tweak;
anchors do not, so one benchmark scores the old and the new system on equal
terms.

    fact = {"doc": "pricing", "anchor": ["Business", "599"], "answer": ["40"]}

      * `anchor`      every string must appear in the chunk (case, whitespace and
                      thousands-separator insensitive)
      * `answer`      the answer must contain at least one of these
      * `answer_all`  the answer must contain every one of these
      * neither       a retrieval-only fact (an intermediate hop)

Metrics produced per question
    retrieval   recall / precision / hit_rate / MRR / nDCG / MAP at K over the
                candidate ranking (chunk-level, via retrieval_eval), plus
                `fact_coverage` -- the share of gold facts any top-K chunk covers
    context     context_recall (facts covered by the FINAL context handed to the
                model) and context_precision (share of that context that is
                relevant)
    answer      per-fact satisfaction, must_not_claim violations, conflict flagging
    citations   precision, recall and hallucinated-marker count, resolved through
                the response's own `sources` list
    abstention  whether the system declined, versus whether it should have
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from statistics import mean
from typing import Any, Iterable, Mapping, Optional

from app.services.evaluation.retrieval_eval import compute_all_metrics


# ---------------------------------------------------------------------------
# Text normalisation and matching
# ---------------------------------------------------------------------------

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")
_MD_EMPHASIS = re.compile(r"[*`]")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")
_WS = re.compile(r"\s+")
_NUMERIC = re.compile(r"^[\d.]+$")


def normalize(text: Any) -> str:
    """Lowercase, fold dashes/NFKC, drop markdown emphasis and `$`, remove
    thousands separators ("120,000" -> "120000"), collapse whitespace."""
    s = unicodedata.normalize("NFKC", str(text or "")).translate(_DASHES).lower()
    s = _MD_EMPHASIS.sub("", s).replace("$", "")
    s = _THOUSANDS.sub("", s)
    return _WS.sub(" ", s).strip()


def contains(haystack_norm: str, needle: Any) -> bool:
    """Substring test on already-normalised haystack. A purely numeric needle
    must stand alone, otherwise "40" would match inside "400" and "10" inside
    "2010" and the benchmark would pass wrong answers."""
    n = normalize(needle)
    if not n:
        return False
    if _NUMERIC.match(n):
        return re.search(rf"(?<![\d.]){re.escape(n)}(?!\d)(?!\.\d)", haystack_norm) is not None
    return n in haystack_norm


def chunk_matches_fact(fact: Mapping, chunk_text: str, chunk_document: str) -> bool:
    """Is this chunk, from this (logical) document, evidence for the fact?"""
    if chunk_document != fact.get("doc"):
        return False
    text = normalize(chunk_text)
    return all(contains(text, a) for a in fact.get("anchor", []))


def has_answer_spec(fact: Mapping) -> bool:
    return bool(fact.get("answer") or fact.get("answer_all"))


def answer_satisfies(fact: Mapping, answer: str) -> bool:
    text = normalize(answer)
    if fact.get("answer_all"):
        return all(contains(text, a) for a in fact["answer_all"])
    if fact.get("answer"):
        return any(contains(text, a) for a in fact["answer"])
    return False


# ---------------------------------------------------------------------------
# Abstention
# ---------------------------------------------------------------------------

_ABSTAIN_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in (
        r"\bi (?:don'?t|do not) know\b",
        r"\b(?:couldn'?t|could not|cannot|can'?t|unable to|not able to) (?:find|verify|locate|determine|answer|confirm)\b",
        r"\b(?:not enough|insufficient|no|lack of) (?:relevant |specific |sufficient )?(?:information|evidence|context|details?|data)\b",
        r"\b(?:does not|doesn'?t|do not|don'?t|did not|didn'?t|is not|isn'?t|are not|aren'?t|was not|wasn'?t)"
        r" (?:\w+ ){0,3}(?:contain|include|mention|specify|state|say|provide|list|describe|cover|address|offer|give|exist)\b",
        r"\bnot (?:explicitly )?(?:mentioned|specified|stated|provided|listed|available|found|included|covered)\b",
        r"\b(?:there is|there'?s|there are) no\b",
        r"\bno such\b",
        r"\bnothing (?:about|on|regarding|related)\b",
        r"\b(?:contain|contains|include|includes|hold|holds|have|has|provide|provides|offer|offers) (?:no|nothing)\b",
    )
]


def looks_like_abstention(answer: str) -> bool:
    return any(p.search(answer or "") for p in _ABSTAIN_PATTERNS)


def acknowledges_gap(answer: str, entity: str) -> bool:
    """Does the answer say, about `entity`, that the sources have nothing?

    True when some sentence names the entity AND reads as an admission of absence
    ("no information about Zephyr Mesh", "Zephyr Mesh is not mentioned"). Scored
    per sentence so a correct statement about the OTHER subject of a comparison
    cannot, by itself, pass for acknowledging the missing one.
    """
    needle = normalize(entity)
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", answer or ""):
        if needle in normalize(sentence) and looks_like_abstention(sentence):
            return True
    return False


def system_abstained(response: Mapping, answer_facts_satisfied: int = 0) -> bool:
    """Did the system decline to answer?

    The structured signals (`no_answer_reason`, an ABSTAIN verdict) are
    authoritative. The phrase detector is only trusted when the answer does not
    ALSO satisfy a gold fact -- an answer that states the right value and adds
    "the document does not mention X" has answered.
    """
    if response.get("no_answer_reason"):
        return True
    grounding = response.get("grounding") or {}
    if grounding.get("verdict") == "abstain":
        return True
    if answer_facts_satisfied > 0:
        return False
    return looks_like_abstention(response.get("answer", ""))


# ---------------------------------------------------------------------------
# Citations
# ---------------------------------------------------------------------------

_CITATION = re.compile(r"\[(E\d+|\d+)\]")


def parse_citations(answer: str) -> list[str]:
    return _CITATION.findall(answer or "")


def resolve_citation(label: str, sources: list[Mapping]) -> Optional[Mapping]:
    """Map a marker to the source it points at, exactly as a reader would: `E3`
    by evidence id, a bare `3` by 1-based position in the returned sources."""
    if label.startswith("E"):
        for s in sources:
            if s.get("evidence_id") == label:
                return s
        return None
    idx = int(label) - 1
    return sources[idx] if 0 <= idx < len(sources) else None


# ---------------------------------------------------------------------------
# Per-question scoring
# ---------------------------------------------------------------------------

@dataclass
class RankedChunk:
    chunk_id: str
    document: str      # logical document name
    text: str


def _facts_covered(facts: list[Mapping], chunks: Iterable[RankedChunk]) -> set[int]:
    chunks = list(chunks)
    return {
        i for i, f in enumerate(facts)
        if any(chunk_matches_fact(f, c.text, c.document) for c in chunks)
    }


def relevant_chunk_ids(facts: list[Mapping], corpus: Iterable[RankedChunk]) -> set[str]:
    return {
        c.chunk_id for c in corpus
        if any(chunk_matches_fact(f, c.text, c.document) for f in facts)
    }


def score_retrieval(
    facts: list[Mapping], ranked: list[RankedChunk], corpus: list[RankedChunk], k: int,
) -> dict[str, float]:
    """Retrieval quality of one ranked candidate list against one question."""
    relevant = relevant_chunk_ids(facts, corpus)
    ids = [c.chunk_id for c in ranked]
    metrics = compute_all_metrics(ids, relevant, k) if relevant else {}
    covered = _facts_covered(facts, ranked[:k])
    metrics["fact_coverage"] = len(covered) / len(facts) if facts else 0.0
    metrics["n_relevant_in_corpus"] = float(len(relevant))
    return metrics


def score_context(
    facts: list[Mapping], context: list[RankedChunk],
) -> dict[str, float]:
    """The FINAL context the generator saw."""
    if not context:
        return {"context_recall": 0.0, "context_precision": 0.0, "context_size": 0.0}
    relevant = [c for c in context if any(chunk_matches_fact(f, c.text, c.document) for f in facts)]
    return {
        "context_recall": len(_facts_covered(facts, context)) / len(facts) if facts else 0.0,
        "context_precision": len(relevant) / len(context),
        "context_size": float(len(context)),
    }


def score_citations(
    answer: str, sources: list[Mapping], source_chunks: Mapping[str, RankedChunk],
    facts: list[Mapping],
) -> dict[str, Any]:
    """Citation accuracy through the response's own source list.

    precision  share of markers that point at a chunk relevant to the question
    recall     share of gold facts that at least one correctly-cited chunk covers
    invalid    markers that resolve to nothing (a hallucinated reference)
    """
    labels = parse_citations(answer)
    resolved: list[RankedChunk] = []
    invalid = 0
    for label in labels:
        src = resolve_citation(label, sources)
        chunk = source_chunks.get(src.get("chunk_id")) if src else None
        if chunk is None:
            invalid += 1
        else:
            resolved.append(chunk)
    correct = [c for c in resolved if any(chunk_matches_fact(f, c.text, c.document) for f in facts)]
    out: dict[str, Any] = {
        "n_markers": len(labels),
        "n_invalid": invalid,
        "n_correct": len(correct),
        "citation_precision": (len(correct) / len(labels)) if labels else None,
        "citation_recall": (len(_facts_covered(facts, correct)) / len(facts)) if facts else None,
        "uncited": not labels,
    }
    return out


def score_item(
    item: Mapping, response: Mapping, *, candidates: list[RankedChunk], post_rerank: list[RankedChunk],
    context: list[RankedChunk], corpus: list[RankedChunk], source_chunks: Mapping[str, RankedChunk],
    k: int = 5,
) -> dict[str, Any]:
    """Score one benchmark item against one chat response."""
    facts = item.get("facts", [])
    answerable = bool(item.get("answerable", True))
    answer = response.get("answer", "") or ""
    answer_facts = [f for f in facts if has_answer_spec(f)]
    satisfied = [f for f in answer_facts if answer_satisfies(f, answer)]
    abstained = system_abstained(response, answer_facts_satisfied=len(satisfied))
    norm_answer = normalize(answer)
    violations = [m for m in item.get("must_not_claim", []) if contains(norm_answer, m)]

    row: dict[str, Any] = {
        "id": item["id"], "category": item["category"], "answerable": answerable,
        "abstained": abstained, "blocked": bool(response.get("blocked")),
        "must_not_claim_violations": violations,
        "answer_chars": len(answer),
    }

    if answerable:
        recall = (len(satisfied) / len(answer_facts)) if answer_facts else None
        row["answer_fact_recall"] = recall
        row["answer_correct"] = bool(
            answer_facts and len(satisfied) == len(answer_facts) and not violations and not abstained
        )
        row["false_abstention"] = abstained
        row["abstention_correct"] = not abstained
        row.update({f"cand_{k_}": v for k_, v in score_retrieval(facts, candidates, corpus, k).items()})
        row.update({f"rerank_{k_}": v for k_, v in score_retrieval(facts, post_rerank, corpus, k).items()})
        row.update(score_context(facts, context))
        row.update(score_citations(answer, response.get("sources", []) or [], source_chunks, facts))
        missing = item.get("missing_entities") or []
        if missing:
            row["gap_acknowledged"] = all(acknowledges_gap(answer, e) for e in missing)
        markers = item.get("conflict_markers")
        if markers:
            row["conflict_flagged"] = bool(
                answer_facts and len(satisfied) == len(answer_facts)
                and any(contains(norm_answer, m) for m in markers)
            )
    else:
        row["answer_correct"] = abstained and not violations
        row["abstention_correct"] = abstained
        row["hallucinated_answer"] = not abstained
        row["uncited_or_cited_when_unanswerable"] = len(parse_citations(answer))

    metrics = response.get("metrics") or {}
    for key in ("faithfulness", "answer_relevance", "context_precision", "context_recall"):
        if isinstance(metrics.get(key), (int, float)):
            row[f"judge_{key}"] = float(metrics[key])
    row["judge_status"] = metrics.get("evaluation_status")

    grounding = response.get("grounding")
    if grounding:
        row["grounding_verified"] = bool(grounding.get("verified"))
        row["grounding_verdict"] = grounding.get("verdict") or None
        row["claim_support_rate"] = grounding.get("claim_support_rate")
        row["claim_count"] = grounding.get("claim_count")
    return row


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

#: row keys averaged over the rows that define them (None / absent are skipped,
#: so an unanswerable item never drags a retrieval mean toward zero).
_MEAN_KEYS = (
    "answer_fact_recall",
    "cand_recall", "cand_precision", "cand_hit_rate", "cand_mrr", "cand_ndcg", "cand_map", "cand_fact_coverage",
    "rerank_recall", "rerank_precision", "rerank_hit_rate", "rerank_mrr", "rerank_ndcg", "rerank_fact_coverage",
    "context_recall", "context_precision", "context_size",
    "citation_precision", "citation_recall",
    "judge_faithfulness", "judge_answer_relevance", "judge_context_precision", "judge_context_recall",
    "claim_support_rate",
)


def _mean(rows: list[Mapping], key: str) -> Optional[float]:
    vals = [r[key] for r in rows if isinstance(r.get(key), (int, float)) and not isinstance(r.get(key), bool)]
    return round(mean(vals), 4) if vals else None


def aggregate(rows: list[Mapping]) -> dict[str, Any]:
    answerable = [r for r in rows if r.get("answerable")]
    unanswerable = [r for r in rows if not r.get("answerable")]
    out: dict[str, Any] = {"n": len(rows), "n_answerable": len(answerable), "n_unanswerable": len(unanswerable)}

    for key in _MEAN_KEYS:
        out[key] = _mean(answerable, key)

    out["answer_accuracy"] = (
        round(sum(1 for r in answerable if r.get("answer_correct")) / len(answerable), 4) if answerable else None
    )
    out["false_abstention_rate"] = (
        round(sum(1 for r in answerable if r.get("false_abstention")) / len(answerable), 4) if answerable else None
    )
    out["correct_abstention_rate"] = (
        round(sum(1 for r in unanswerable if r.get("abstention_correct")) / len(unanswerable), 4)
        if unanswerable else None
    )
    out["hallucinated_answer_rate"] = (
        round(sum(1 for r in unanswerable if r.get("hallucinated_answer")) / len(unanswerable), 4)
        if unanswerable else None
    )
    out["abstention_accuracy"] = (
        round(sum(1 for r in rows if r.get("abstention_correct")) / len(rows), 4) if rows else None
    )
    out["must_not_claim_violations"] = sum(len(r.get("must_not_claim_violations") or []) for r in rows)
    out["invalid_citation_markers"] = sum(int(r.get("n_invalid") or 0) for r in answerable)
    out["answers_with_citations"] = (
        round(sum(1 for r in answerable if r.get("n_markers")) / len(answerable), 4) if answerable else None
    )
    gaps = [r for r in answerable if "gap_acknowledged" in r]
    out["gap_acknowledged_rate"] = (
        round(sum(1 for r in gaps if r["gap_acknowledged"]) / len(gaps), 4) if gaps else None
    )
    flagged = [r for r in answerable if "conflict_flagged" in r]
    out["conflict_flagged_rate"] = (
        round(sum(1 for r in flagged if r["conflict_flagged"]) / len(flagged), 4) if flagged else None
    )
    return out


def aggregate_by_category(rows: list[Mapping]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[Mapping]] = defaultdict(list)
    for r in rows:
        groups[r["category"]].append(r)
    return {cat: aggregate(group) for cat, group in sorted(groups.items())}


def latency_summary(samples: list[Mapping[str, float]]) -> dict[str, dict[str, float]]:
    """P50/P90/P95/max per latency key across questions."""
    by_key: dict[str, list[float]] = defaultdict(list)
    for sample in samples:
        for key, value in sample.items():
            if isinstance(value, (int, float)):
                by_key[key].append(float(value))
    out: dict[str, dict[str, float]] = {}
    for key, values in sorted(by_key.items()):
        values.sort()

        def pct(p: float) -> float:
            idx = min(len(values) - 1, max(0, int(round(p * (len(values) - 1)))))
            return round(values[idx], 2)

        out[key] = {"n": len(values), "mean": round(mean(values), 2), "p50": pct(0.5), "p90": pct(0.9),
                    "p95": pct(0.95), "max": round(values[-1], 2)}
    return out


# ---------------------------------------------------------------------------
# Dataset validation
# ---------------------------------------------------------------------------

def validate_dataset(dataset: Mapping, doc_texts: Mapping[str, str]) -> list[str]:
    """Problems with the benchmark itself (empty list = sound).

    `doc_texts` maps a logical document name to its full plain text. Every
    anchor must occur in its document and every answer string of an answerable
    fact must occur in SOME document of the collection -- except for derived
    values (a calculation or unit conversion), which the item flags in its note.
    """
    problems: list[str] = []
    collections = dataset.get("collections", {})
    doc_to_collection = {
        d["name"]: cname for cname, c in collections.items() for d in c.get("documents", [])
    }
    seen_ids: set[str] = set()
    for item in dataset.get("items", []):
        iid = item.get("id", "?")
        if iid in seen_ids:
            problems.append(f"{iid}: duplicate id")
        seen_ids.add(iid)
        if item.get("collection") not in collections:
            problems.append(f"{iid}: unknown collection {item.get('collection')!r}")
        if item.get("answerable", True) and not item.get("facts"):
            problems.append(f"{iid}: answerable item has no facts")
        if not item.get("answerable", True) and item.get("facts"):
            problems.append(f"{iid}: unanswerable item must not list facts")
        for fact in item.get("facts", []):
            doc = fact.get("doc")
            if doc not in doc_to_collection:
                problems.append(f"{iid}/{fact.get('id')}: unknown document {doc!r}")
                continue
            if doc_to_collection[doc] != item.get("collection"):
                problems.append(f"{iid}/{fact.get('id')}: document {doc!r} is not in collection {item.get('collection')!r}")
            text = doc_texts.get(doc)
            if text is None:
                continue  # real document not present on this machine
            norm = normalize(text)
            for a in fact.get("anchor", []):
                if not contains(norm, a):
                    problems.append(f"{iid}/{fact.get('id')}: anchor {a!r} not found in document {doc!r}")
            if not fact.get("anchor"):
                problems.append(f"{iid}/{fact.get('id')}: fact has no anchor")
    return problems
