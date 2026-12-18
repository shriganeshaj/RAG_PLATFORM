"""Token budgeting for small-context models.

One place that answers "does this fit in the model's window?" and refuses —
loudly, never by silently truncating — when it does not.

Budget for one call (window W, default 8192):

    W = system_prompt + input_text + max_output + safety_margin

`input_budget()` is what is left for the variable text once the (counted, not
guessed) system prompt, the requested output and the margin are paid for.
Token counts come from `app.core.tokens`, which is calibrated against the
endpoint's own `usage.prompt_tokens` (within ~1%).
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Sequence

from app.core.logger import get_logger
from app.core.model_context import peek_context_window, resolve_context_window
from app.core.tokens import _get_encoding, count_message_tokens, count_tokens, encode_ids

logger = get_logger(__name__)

DEFAULT_SAFETY_MARGIN = 800
DEFAULT_OVERLAP_TOKENS = 100


class OverBudgetError(RuntimeError):
    """A prompt would not fit the model window. Never caught-and-truncated:
    callers must re-pack (smaller batch) or fail the item visibly."""

    def __init__(self, prompt_tokens: int, max_output: int, window: int, margin: int, label: str = ""):
        self.prompt_tokens = prompt_tokens
        self.max_output = max_output
        self.window = window
        self.margin = margin
        self.label = label
        super().__init__(
            f"Over token budget{f' ({label})' if label else ''}: prompt {prompt_tokens} + "
            f"max_output {max_output} + margin {margin} = {prompt_tokens + max_output + margin} "
            f"> window {window}"
        )


@dataclass
class BudgetStats:
    """Observed prompt sizes, so the real headroom can be verified from logs
    and /api/health instead of assumed.

    `near_limit` counts calls that used more than 90% of the window (prompt +
    reserved output); `over_budget` counts calls that would not have fit (sent
    anyway in warn mode, refused in enforce mode); `overflow_errors` counts
    context-length rejections that came back FROM the provider, i.e. the ones
    the pre-inference check failed to prevent."""
    calls: int = 0
    max_prompt_tokens: int = 0
    max_total_tokens: int = 0
    window: int = 0
    rejected: int = 0
    near_limit: int = 0
    over_budget: int = 0
    overflow_errors: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def observe(self, prompt_tokens: int, total_tokens: int = 0, window: int = 0) -> None:
        with self._lock:
            self.calls += 1
            self.max_prompt_tokens = max(self.max_prompt_tokens, prompt_tokens)
            if total_tokens:
                self.max_total_tokens = max(self.max_total_tokens, total_tokens)
            if window:
                self.window = window
                if total_tokens > 0.9 * window:
                    self.near_limit += 1

    def reject(self) -> None:
        with self._lock:
            self.rejected += 1

    def over(self) -> None:
        with self._lock:
            self.over_budget += 1

    def overflow(self) -> None:
        with self._lock:
            self.overflow_errors += 1

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "calls": self.calls, "max_prompt_tokens": self.max_prompt_tokens,
                "max_total_tokens": self.max_total_tokens, "window": self.window,
                "peak_utilization": round(self.max_total_tokens / self.window, 3) if self.window else None,
                "near_limit": self.near_limit, "over_budget": self.over_budget,
                "rejected": self.rejected, "overflow_errors": self.overflow_errors,
            }


#: Process-wide stats for the pre-inference check on every LLM call (see
#: `preflight`). Per-instance `TokenBudget.stats` stay separate so a summarizer's
#: numbers are not mixed with the rest of the platform's.
GLOBAL_STATS = BudgetStats()


@dataclass
class TokenBudget:
    window: int = 8192
    safety_margin: int = DEFAULT_SAFETY_MARGIN
    stats: BudgetStats = field(default_factory=BudgetStats)

    @classmethod
    def from_settings(cls, settings, model: Optional[str] = None) -> "TokenBudget":
        window = resolve_context_window(settings, model).total_tokens
        margin = int(getattr(settings, "llm_safety_margin_tokens", DEFAULT_SAFETY_MARGIN))
        return cls(window=window, safety_margin=margin)

    # -- sizing ----------------------------------------------------------

    def input_budget(self, system: str, max_output: int, overhead: str = "") -> int:
        """Tokens available for the variable input text, after the counted
        system prompt, any fixed template text (`overhead`), per-message
        framing, the requested output and the safety margin."""
        fixed = count_message_tokens([
            {"role": "system", "content": system},
            {"role": "user", "content": overhead},
        ])
        return max(0, self.window - fixed - max_output - self.safety_margin)

    # -- enforcement -----------------------------------------------------

    def guard(self, messages: list[dict], max_output: int, label: str = "", image_count: int = 0) -> int:
        """Raise OverBudgetError unless the request fits. Returns the counted
        prompt tokens. Call immediately before EVERY LLM call."""
        prompt_tokens = count_message_tokens(messages, image_count=image_count)
        self.stats.observe(prompt_tokens)
        if prompt_tokens + max_output + self.safety_margin > self.window:
            self.stats.reject()
            err = OverBudgetError(prompt_tokens, max_output, self.window, self.safety_margin, label)
            logger.error("%s", err)
            raise err
        return prompt_tokens

    # -- packing ---------------------------------------------------------

    def split_by_tokens(
        self, text: str, max_tokens: int, overlap: int = DEFAULT_OVERLAP_TOKENS,
    ) -> list[str]:
        """Split `text` into pieces of at most `max_tokens`, consecutive pieces
        sharing `overlap` tokens so no sentence is cut without context."""
        return split_by_tokens(text, max_tokens, overlap)

    def pack(
        self, items: Sequence[str], max_tokens: int, joiner_tokens: int = 2,
        count: Callable[[str], int] = count_tokens,
    ) -> list[list[str]]:
        """Greedy, order-preserving packing of items into groups whose total
        tokens stay <= max_tokens. An item that alone exceeds the budget is NOT
        passed through: it is split by tokens (with overlap) first, so every
        returned group is guaranteed to fit."""
        groups: list[list[str]] = []
        current: list[str] = []
        used = 0
        for item in items:
            for piece in _fit(item, max_tokens, count):
                cost = count(piece) + joiner_tokens
                if current and used + cost > max_tokens:
                    groups.append(current)
                    current, used = [], 0
                current.append(piece)
                used += cost
        if current:
            groups.append(current)
        return groups


def _fit(item: str, max_tokens: int, count: Callable[[str], int]) -> Iterable[str]:
    if count(item) <= max_tokens:
        return [item]
    return split_by_tokens(item, max_tokens, DEFAULT_OVERLAP_TOKENS)


def split_by_tokens(text: str, max_tokens: int, overlap: int = DEFAULT_OVERLAP_TOKENS) -> list[str]:
    if max_tokens <= 0:
        raise ValueError("max_tokens must be positive")
    overlap = max(0, min(overlap, max_tokens // 2))
    step = max_tokens - overlap
    enc = _get_encoding()
    if enc is None:
        words = text.split()
        # Conservative: ~0.75 words/token, matching count_tokens' fallback.
        w_max = max(1, int(max_tokens * 0.75))
        w_step = max(1, w_max - int(overlap * 0.75))
        return [" ".join(words[i:i + w_max]) for i in range(0, len(words), w_step)] or [text]
    ids = encode_ids(enc, text)
    if len(ids) <= max_tokens:
        return [text]
    pieces = []
    for start in range(0, len(ids), step):
        pieces.append(enc.decode(ids[start:start + max_tokens]))
        if start + max_tokens >= len(ids):
            break
    return pieces


def tail_by_tokens(text: str, n: int) -> str:
    """The last ~`n` tokens of `text` (whole text if shorter)."""
    if n <= 0 or not text:
        return ""
    enc = _get_encoding()
    if enc is None:
        words = text.split()
        return " ".join(words[-max(1, int(n * 0.75)):])
    ids = encode_ids(enc, text)
    return text if len(ids) <= n else enc.decode(ids[-n:])


def _count_images(messages: list[dict]) -> int:
    n = 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            n += sum(1 for part in content if isinstance(part, dict) and part.get("type") == "image_url")
    return n


def preflight(
    settings, messages: list[dict], max_tokens: int, model: Optional[str] = None, label: str = "llm",
) -> int:
    """Validate the COMPLETE serialized request before it is sent.

    Counts the real prompt (every message, role framing and attached image) with
    the calibrated tokenizer, adds the output the call reserves, and checks that
    the total plus a small drift margin fits the model's window. Runs at the one
    place every chat call passes (`llm_client.chat_completion` / streaming), so
    no caller can skip it.

    `LLM_BUDGET_GUARD` selects the behaviour:
      off      do nothing
      warn     (default) record stats and log a warning, send anyway
      enforce  raise OverBudgetError, never send an over-budget prompt

    The drift margin (`LLM_GUARD_MARGIN_TOKENS`, default 256) only has to cover
    tokenizer mismatch (measured: up to ~2% under-count on this endpoint). It is
    deliberately much smaller than the summarizer's planning margin, because this
    check is the last line of defence, not the place to leave headroom.
    Returns the counted prompt tokens (0 when off).
    """
    mode = str(getattr(settings, "llm_budget_guard", "warn") or "warn").lower()
    if mode == "off":
        return 0
    window = peek_context_window(settings, model).total_tokens
    margin = int(getattr(settings, "llm_guard_margin_tokens", 256))
    prompt = count_message_tokens(messages, image_count=_count_images(messages))
    total = prompt + max(0, int(max_tokens))
    GLOBAL_STATS.observe(prompt, total, window)
    if total + margin > window:
        GLOBAL_STATS.over()
        err = OverBudgetError(prompt, int(max_tokens), window, margin, label)
        if mode == "enforce":
            GLOBAL_STATS.reject()
            logger.error("%s", err)
            raise err
        logger.warning("%s - warn mode, sending anyway.", err)
    return prompt
