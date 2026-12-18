"""Output checks for a token stream.

A streamed answer reaches the user before the model has finished writing it, so the checks that
need the WHOLE answer (system-prompt leakage, PII grounding, markup, length) cannot run first.
The platform's stream policy (Settings.guardrail_stream_policy, per-tenant tightenable) is:

  provisional  tokens are sent as produced, screened as they go for what can be recognised
               locally (secrets), and once the stream ends the finished text is checked in full.
               If that changes anything, a `replace` frame carries the corrected text and the
               client must overwrite what it showed. The `done` frame says `provisional: true`
               because the text was not claim-verified; a streamed answer is never presented as
               verified.
  buffered     nothing is sent until the whole answer has passed every output check (one `delta`
               with the final text). The time-to-first-token advantage is given up for it.

Claim verification already forces buffering when it is enabled (see chat.py), so a verified answer
is never streamed unchecked.

HOW THE RUNNING SCREEN STAYS FAST. Text is released up to the last whitespace, so ordinary prose
flows token by token with no added delay. Only what could still BECOME a secret is held back:

  * the trailing unbroken word (an access key or token is one unbroken run, so it is held until it
    ends and can be judged whole);
  * a credential keyword and what follows it ("password", "api key", "Bearer", "AccountKey"...),
    because the value usually follows after a space or colon;
  * an unterminated private-key block, until its END line arrives.

What this cannot do: recall text already sent. A secret that is only recognisable by a rule needing
context from LATER in the answer can still be shown briefly; the `replace` frame then corrects the
client's copy, and the stored trace and every later consumer see the corrected text.
"""
from __future__ import annotations

import re
from typing import Iterable

from app.guardrails.output_guard import Finding, find_secrets, _label

# Credential vocabulary: when one of these appears near the end of the text, what follows may be the secret.
_KEYWORD = re.compile(
    r"(?i)(?:password|passwd|pwd|passphrase|secret|api[_\-\s]?key|access[_\-\s]?key|auth[_\-\s]?token|token|"
    r"private[_\-\s]?key|credential|accountkey|sharedaccesskey|bearer|authorization)s?\b[^\n]{0,60}$"
)
# Cheap pre-check: the full secret scan only runs when the text being judged contains something that
# could be (the start of) a credential, so plain prose costs a single regex search per token.
_TRIGGER = re.compile(
    r"AKIA|ASIA|AGPA|AIDA|AROA|ANPA|gh[pousr]_|github_pat_|xox[abprs]-|sk_|rk_|sk-|AIza|eyJ|://|-----|"
    r"(?i:bearer|password|passwd|pwd|passphrase|secret|key|token|credential|authorization)"
)
_WINDOW = 400            # only this much before the release point is re-scanned (bounds the work per token)
_MAX_HOLD = 1200         # never hold more than this, whatever it looks like


class StreamGuard:
    def __init__(self, policy, known_secrets: Iterable[str] = ()):
        self._redact = bool(getattr(policy, "redact_secrets", True))
        self._known = list(known_secrets)
        self.raw = ""
        self._released = 0            # characters of `raw` already decided (sent or deliberately dropped)
        self.emitted = ""             # exactly what the client has been sent

    def feed(self, delta: str) -> str:
        self.raw += delta or ""
        return self._release(final=False)

    def flush(self) -> str:
        return self._release(final=True)

    # -- how much of the text may leave now -------------------------------------------------
    def _hold_from(self) -> int:
        """Index in `raw` from which text must stay inside, or len(raw) if all of it may go.
        Everything here looks only at the END of the text, so the cost per token does not grow
        with the length of the answer."""
        raw = self.raw
        end = len(raw)
        # The trailing unbroken word.
        cut = end
        while cut > self._released and not raw[cut - 1].isspace():
            cut -= 1
            if end - cut > _MAX_HOLD:
                return end                       # no whitespace for a long way: stop holding
        # A credential keyword in the last stretch, and whatever follows it.
        tail_start = max(self._released, end - 90)
        keyword = _KEYWORD.search(raw[tail_start:])
        if keyword:
            cut = min(cut, tail_start + keyword.start())
        # An unterminated private-key block.
        begin = raw.rfind("-----BEGIN", max(0, end - 4000))
        if begin != -1 and "PRIVATE KEY" in raw[begin:begin + 60] and "-----END" not in raw[begin:]:
            cut = min(cut, begin)
        if end - cut > _MAX_HOLD:
            return end
        return max(cut, self._released)

    def _release(self, final: bool) -> str:
        if not self.raw:
            return ""
        limit = len(self.raw) if final else self._hold_from()
        if limit <= self._released:
            return ""
        base = max(0, self._released - _WINDOW)
        spans = []
        if self._redact:
            window = self.raw[base:limit if final else len(self.raw)]
            if _TRIGGER.search(window) or any(k in window for k in self._known):
                for sp in find_secrets(window, self._known):
                    spans.append(Finding(sp.kind, sp.label, sp.start + base, sp.end + base))
        if not final:
            # A secret that straddles the release point: stop short of it.
            for sp in spans:
                if sp.start < limit < sp.end:
                    limit = max(self._released, sp.start)
            if limit <= self._released:
                return ""
        out: list[str] = []
        cursor = self._released
        for sp in sorted((s for s in spans if s.end > self._released and s.start < limit), key=lambda s: s.start):
            start = max(sp.start, cursor)
            out.append(self.raw[cursor:start])
            if sp.start >= self._released:
                out.append(_label(Finding(sp.kind, sp.label)))
            cursor = max(cursor, min(sp.end, limit))
        out.append(self.raw[cursor:limit])
        self._released = limit
        text = "".join(out)
        self.emitted += text
        return text
