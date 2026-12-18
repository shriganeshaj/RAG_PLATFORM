"""Centralized token-budget allocator for one generation request.

The old logic (generation_service._fit_to_context) fitted a request in this order:
shrink the answer to a 256-token floor -> compress -> drop context blocks from the
END. On the observed request ("what is mlops") that produced: prompt ~7,997 of an
8,192 window, answer budget 800 -> 256 (the answer was then cut mid-sentence), and
two blocks dropped purely because they were ranked last -- with no idea whether
either carried a fact the question needed.

This module replaces that with one explicit budget:

    window - safety_margin                                  usable
      - system / developer instructions                     reserved (counted)
      - conversation history                                reserved (counted)
      - current question + query/answer plan                reserved (counted)
      - template + per-block metadata/citation headers      reserved (counted)
      - verification/repair headroom (when those run)       reserved
      - the answer                                          requested, floored per style
      = evidence                                            what is left

Evidence blocks are then chosen, not truncated. Levers, in this order, each
recorded in the report so a trace shows exactly what was given up and why:

  1. drop blocks that add the least: graph-attached neighbours nobody scored,
     near-duplicates of a kept block, front matter (cover/copyright pages)
  2. (auto style only) shrink the answer toward ITS floor -- an explicitly
     requested style is never shrunk before evidence is
  3. drop the lowest value-per-token UNPROTECTED blocks
  4. (explicit styles) shrink the answer toward the style floor, flagged
  5. only then touch PROTECTED blocks (the best support of a required fact),
     lowest-ranked first, and say which facts are now at risk

Pure functions on counted tokens: no I/O, so every rule is unit-testable.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

# Answer sizes per style: (target, floor). `target` is what was asked for; `floor` is
# the least the allocator may grant before it reports the answer as reduced. Targets
# match models.schemas.ANSWER_STYLE_MAX_TOKENS (auto = the historical 800).
DEFAULT_STYLE_BUDGETS: dict[str, tuple[int, int]] = {
    "one_line": (160, 80),
    "brief": (400, 200),
    "auto": (800, 400),
    "detailed": (1600, 900),
}


@dataclass(frozen=True)
class Block:
    """One evidence block as the allocator sees it. `tokens` is the full cost of
    rendering it: body + its metadata/citation header + any attached image."""
    key: int                      # position in the ranked input list
    tokens: int
    rank: int                     # 0 = best
    kind: str = "text"            # text | image | table | graph
    protected: bool = False       # best support of a required fact
    scored: bool = True           # False: attached by expansion, never reranked
    text: str = ""                # only used for duplicate / front-matter detection
    page: Optional[int] = None


@dataclass
class Allocation:
    keep: list[int]               # block keys, in original order
    answer_tokens: int
    report: dict = field(default_factory=dict)


_SHINGLE = 5
MAX_ANSWER_SHARE = 0.65
_FRONT_MATTER = re.compile(
    r"(o'?reilly|isbn|all rights reserved|copyright|first edition|printed in|cover designer|"
    r"table of contents|colophon|about the author)", re.I,
)


def _shingles(text: str) -> set[str]:
    words = re.findall(r"\w+", (text or "").lower())
    if len(words) < _SHINGLE:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + _SHINGLE]) for i in range(len(words) - _SHINGLE + 1)}


def near_duplicates(blocks: Sequence[Block], threshold: float = 0.6) -> dict[int, int]:
    """key of a later block -> key of the earlier block it largely repeats."""
    sigs = {b.key: _shingles(b.text) for b in blocks}
    dup: dict[int, int] = {}
    ordered = sorted(blocks, key=lambda b: b.rank)
    for i, b in enumerate(ordered):
        a = sigs[b.key]
        if not a:
            continue
        for earlier in ordered[:i]:
            if earlier.key in dup:
                continue
            e = sigs[earlier.key]
            if e and len(a & e) / max(1, min(len(a), len(e))) >= threshold:
                dup[b.key] = earlier.key
                break
    return dup


def is_front_matter(block: Block) -> bool:
    """A cover / copyright / contents page: costs tokens, answers nothing. Only
    early pages qualify, so a body page that merely mentions a publisher does not."""
    if block.page is not None and block.page > 6:
        return False
    return bool(_FRONT_MATTER.search(block.text or "")) and len(re.findall(r"[.!?]\s", block.text or "")) < 6


def _value(block: Block, dup: dict[int, int], front: set[int]) -> float:
    """Relative usefulness for keeping, rank-based and discounted for the cheap-to-lose kinds."""
    v = 1.0 / (1.0 + block.rank)
    if not block.scored:
        v *= 0.5
    if block.kind == "graph":
        v *= 0.6
    if block.key in dup:
        v *= 0.25
    if block.key in front:
        v *= 0.3
    return v


def allocate(
    *,
    window: int,
    safety_margin: int,
    headroom: float,
    system_tokens: int,
    question_tokens: int,
    template_tokens: int = 0,
    history_tokens: int = 0,
    plan_tokens: int = 0,
    verification_reserve: int = 0,
    blocks: Sequence[Block],
    style: str = "auto",
    style_budgets: Optional[dict[str, tuple[int, int]]] = None,
    min_blocks: int = 1,
) -> Allocation:
    target, floor = (
        (style_budgets or {}).get(style) or DEFAULT_STYLE_BUDGETS.get(style) or DEFAULT_STYLE_BUDGETS["auto"]
    )
    floor = min(floor, target)
    scale = lambda n: int(math.ceil(n * headroom))  # noqa: E731 — tokenizer drift applies to all counted text

    usable = window - safety_margin
    fixed = scale(system_tokens + history_tokens + question_tokens + plan_tokens + template_tokens)
    fixed += verification_reserve
    blocks = list(blocks)
    dup = near_duplicates(blocks)
    front = {b.key for b in blocks if is_front_matter(b)}

    keep = {b.key: b for b in blocks}
    dropped: list[dict] = []
    levers: list[str] = []
    requested = target
    # An answer may claim at most MAX_ANSWER_SHARE of what is left after the unavoidable reservations.
    # On a normal window this never binds; on a tiny one it stops "detailed" from taking every token
    # and leaving nothing to be detailed ABOUT. Recorded as a lever, never silent.
    share_cap = int((usable - fixed) * MAX_ANSWER_SHARE)
    if target > share_cap:
        target = max(floor, share_cap)
        levers.append("cap_answer_to_window")
    granted = target

    def evidence_tokens() -> int:
        return sum(scale(b.tokens) for b in keep.values())

    def room(for_answer: int) -> int:
        return usable - fixed - for_answer

    def drop(b: Block, why: str) -> None:
        keep.pop(b.key, None)
        dropped.append({"key": b.key, "rank": b.rank, "tokens": b.tokens, "reason": why,
                        "protected": b.protected})

    def over(answer: int) -> bool:
        return evidence_tokens() > room(answer)

    # 1. blocks that add the least -- never a protected one
    if over(granted):
        cheap = [b for b in keep.values() if not b.protected and (b.key in dup or b.key in front or not b.scored)]
        for b in sorted(cheap, key=lambda b: _value(b, dup, front)):
            if not over(granted) or len(keep) <= min_blocks:
                break
            why = ("duplicate_of_%d" % dup[b.key]) if b.key in dup else ("front_matter" if b.key in front else "unscored_expansion")
            drop(b, why)
            levers.append("drop_low_information")

    # 2. auto only: the answer flexes down toward its floor before more evidence goes
    if over(granted) and style == "auto":
        fit = max(floor, min(granted, room(0) - evidence_tokens()))
        if fit < granted:
            granted = fit
            levers.append("shrink_answer_auto")

    # 3. lowest value-per-token among UNPROTECTED blocks
    while over(granted) and len(keep) > min_blocks:
        candidates = [b for b in keep.values() if not b.protected]
        if not candidates:
            break
        worst = min(candidates, key=lambda b: _value(b, dup, front) / max(1, b.tokens))
        drop(worst, "lowest_value_per_token")
        levers.append("drop_lowest_value")

    # 4. explicit style: now (and only now) the answer may shrink, down to its floor, flagged
    if over(granted) and style != "auto" and granted > floor:
        fit = max(floor, min(granted, room(0) - evidence_tokens()))
        if fit < granted:
            granted = fit
            levers.append("shrink_answer_explicit")

    # 5. last resort: protected blocks, lowest-ranked first
    risk: list[int] = []
    while over(granted) and len(keep) > min_blocks:
        worst = max(keep.values(), key=lambda b: b.rank)
        risk.append(worst.key)
        drop(worst, "protected_block_dropped_last_resort")
        levers.append("drop_protected")

    # a lone oversized block can still not fit: shrink the answer to the floor so the request is
    # sent as small as it can be; the caller logs the remaining overflow instead of hiding it.
    still_over = over(granted)
    if still_over:
        granted = max(1, min(granted, floor))

    kept_keys = sorted(keep)
    report = {
        "window": window,
        "safety_margin": safety_margin,
        "usable": usable,
        "headroom": headroom,
        "reserved": {
            "system": scale(system_tokens), "history": scale(history_tokens),
            "question": scale(question_tokens), "plan": scale(plan_tokens),
            "template": scale(template_tokens), "verification": verification_reserve,
        },
        "evidence_available": max(0, room(granted)),
        "evidence_used": evidence_tokens(),
        "answer": {"style": style, "requested": requested, "granted": granted, "floor": floor,
                   "reduced": granted < requested},
        "blocks_in": len(blocks),
        "blocks_kept": len(kept_keys),
        "dropped": dropped,
        "levers": list(dict.fromkeys(levers)),
        "protected_dropped": risk,
        "over_budget": still_over,
    }
    return Allocation(keep=kept_keys, answer_tokens=granted, report=report)


def required_chunk_ids(manifest, per_fact: int = 2) -> frozenset[str]:
    """Chunks the allocator must not drop casually: the best `per_fact` supports of every
    fact that has any, and ALL chunks of a conflicting fact (dropping one side of a
    conflict hides the conflict). `manifest` is an EvidenceManifest or None."""
    out: set[str] = set()
    if manifest is None:
        return frozenset()
    for entry in getattr(manifest, "entries", []) or []:
        ids = list(getattr(entry, "chunk_ids", []) or [])
        out.update(ids[:per_fact])
        out.update(getattr(entry, "conflicting_chunk_ids", []) or [])
    return frozenset(out)
