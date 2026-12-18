"""What may leave in a generated answer.

The answer is untrusted output of a model that read untrusted documents. Before it reaches the
user (or a log, or a downstream renderer) it is checked for:

  secrets          credentials, keys, tokens, private keys, and any value this deployment
                   itself holds as a secret. Always removed: a model producing a secret is
                   never a reason to show it. Matching is by format AND, for "password: x"
                   style assignments, by value (entropy, placeholder words), so ordinary
                   prose about passwords is not mangled.
  personal data    emails, phone numbers, government IDs, card numbers. Context-aware: a value
                   that the user wrote, or that appears in a passage this user is AUTHORISED to
                   read, is the answer doing its job and is kept. A value that is in neither
                   came from somewhere the user was not shown (model memory, another tenant's
                   data, a leak), and is redacted. IDs are validated by checksum, not shape alone.
  prompt leakage   verbatim runs of this platform's own system prompts.
  unsafe markup    script/iframe/object/style, event handlers, javascript:/data: links, and
                   Markdown images from other hosts (an image URL is a free channel for
                   smuggling data out in its query string).
  size             an answer over the configured bound is cut, not rendered whole.

Nothing here decides whether the answer is TRUE; that is claim verification's job. This stage
decides whether it is SAFE to show. Results are content-free summaries plus the cleaned text.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from app.guardrails.decisions import (
    Action, GuardrailDecision, Reason, Stage, allow, redacted,
)

REDACTION = "[redacted]"


@dataclass
class Finding:
    kind: str            # secret | pii | prompt_leak | markup | image | length
    label: str           # e.g. "aws_access_key", "email"
    start: int = 0
    end: int = 0


@dataclass
class OutputResult:
    text: str
    decision: GuardrailDecision
    findings: list[Finding] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.findings)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for f in self.findings:
            key = f"{f.kind}:{f.label}"
            out[key] = out.get(key, 0) + 1
        return out


# ── secrets ───────────────────────────────────────────────────────────────────

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (name, re.compile(pattern, re.MULTILINE)) for name, pattern in (
        ("private_key", r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY(?: BLOCK)?-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)"),
        ("aws_access_key", r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[0-9A-Z]{16}\b"),
        ("github_token", r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b"),
        ("slack_token", r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
        ("stripe_key", r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b"),
        ("google_api_key", r"\bAIza[0-9A-Za-z_\-]{35}\b"),
        ("openai_style_key", r"\bsk-(?:proj-|live-|ant-)?[A-Za-z0-9_\-]{20,}\b"),
        ("jwt", r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"),
        ("bearer_token", r"\b[Bb]earer\s+[A-Za-z0-9._~+/\-]{20,}=*"),
        ("url_credentials", r"\b[a-z][a-z0-9+.\-]{2,15}://[^\s/:@]{1,64}:[^\s/@]{3,128}@[^\s/]{3,}"),
    )
)

# "password: hunter2", "API_KEY = abc123...", "secret=...": the VALUE is judged, not just the key name.
_ASSIGNMENT = re.compile(
    r"""(?ix)
    \b(?P<key>(?:[a-z0-9_.\-]*?)(?:password|passwd|pwd|passphrase|secret|api[_\-\s]?key|access[_\-\s]?key|auth[_\-\s]?token|
        token|private[_\-\s]?key|client[_\-\s]?secret|credential|accountkey|sharedaccesskey|(?:storage|signing|encryption)[_\-\s]?key)s?)
    (?:\s+[a-z0-9_]{1,15}){0,4}?\s*(?:=|:|is\b|was\b|=>)\s*
    ["'`]?(?P<value>[^\s"'`,;<>)\]}]{6,200})["'`]?
    """,
)
_PLACEHOLDER = re.compile(
    r"(?i)^(?:your[_\-]?.*|<.*>|\[.*\]|\{.*\}|x{3,}|\*{3,}|\.{3,}|changeme|change[_\-]me|password|passw0rd|example.*|sample.*|"
    r"placeholder|redacted|\[redacted\]|none|null|true|false|todo|tbd|n/a|secret|token|string|hunter2|"
    r"\$\{.*\}|\$[A-Z_]+|%[A-Z_]+%)$"
)


def shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    total = len(value)
    return -sum((n / total) * math.log2(n / total) for n in counts.values())


def _looks_like_secret_value(value: str) -> bool:
    if _PLACEHOLDER.match(value):
        return False
    if value.lower() in {"required", "optional", "enabled", "disabled", "hidden", "masked", "stored", "missing"}:
        return False
    if len(value) >= 8 and shannon_entropy(value) >= 2.8 and re.search(r"[A-Za-z]", value) and re.search(r"[\d\W_]", value):
        return True
    # A long single-case word is prose ("authentication"); a mixed alphanumeric run is a credential.
    return len(value) >= 12 and bool(re.search(r"[A-Za-z]", value)) and bool(re.search(r"\d", value))


def known_secret_values(settings) -> list[str]:
    """Values this deployment itself treats as secret, so that the model repeating one of them
    (because it was in a prompt, a document, or an error) is caught by value."""
    out: list[str] = []
    try:
        data = settings.model_dump() if hasattr(settings, "model_dump") else vars(settings)
    except Exception:  # noqa: BLE001
        return out
    for name, value in data.items():
        low = name.lower()
        if not isinstance(value, str) or len(value) < 8:
            continue
        if any(word in low for word in ("api_key", "secret", "password", "token", "private_key", "jwt_key", "signing")):
            if not low.endswith(("_enabled", "_url", "_host", "_name", "_header", "_path", "_ttl", "_seconds")):
                out.append(value)
    return out


def find_secrets(text: str, known: Iterable[str] = ()) -> list[Finding]:
    findings: list[Finding] = []
    for name, pattern in _SECRET_PATTERNS:
        for m in pattern.finditer(text):
            findings.append(Finding("secret", name, m.start(), m.end()))
    for m in _ASSIGNMENT.finditer(text):
        value = m.group("value")
        if _looks_like_secret_value(value):
            findings.append(Finding("secret", "credential_assignment", m.start("value"), m.end("value")))
    for value in known:
        start = 0
        while value and (idx := text.find(value, start)) != -1:
            findings.append(Finding("secret", "deployment_secret", idx, idx + len(value)))
            start = idx + len(value)
    return _merge(findings)


# ── personal data ─────────────────────────────────────────────────────────────

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9\-]{1,63}(?:\.[A-Za-z0-9\-]{1,63})*\.[A-Za-z]{2,24}\b")
_PHONE = re.compile(r"(?<![\w.\-])(?:\+\d{1,3}[\s\-.]?)?(?:\(\d{2,4}\)[\s\-.]?)?\d{2,5}(?:[\s\-.]\d{2,5}){1,3}(?!\w)(?!\.\d)")
_AADHAAR = re.compile(r"(?<!\d)(?<!\d[\s\-])\d{4}[\s\-]?\d{4}[\s\-]?\d{4}(?![\s\-]?\d)")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_CARD = re.compile(r"(?<!\d)\d(?:[ \-]?\d){12,18}(?!\d)")

_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 2, 3, 4, 0, 6, 7, 8, 9, 5), (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7), (4, 0, 1, 2, 3, 9, 5, 6, 7, 8), (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2), (7, 6, 5, 9, 8, 2, 1, 0, 4, 3), (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 5, 7, 6, 2, 8, 3, 0, 9, 4), (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7), (9, 4, 5, 3, 1, 2, 6, 8, 7, 0), (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5), (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def verhoeff_valid(number: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(number)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[i % 8][int(ch)]]
    return c == 0


def luhn_valid(number: str) -> bool:
    total, alt = 0, False
    for ch in reversed(number):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _canon(value: str) -> str:
    """Comparison form: lower-case, no spaces or separators."""
    return re.sub(r"[\s\-.()]", "", value).lower()


def find_pii(text: str) -> list[Finding]:
    findings: list[Finding] = []
    for m in _EMAIL.finditer(text):
        findings.append(Finding("pii", "email", m.start(), m.end()))
    for m in _AADHAAR.finditer(text):
        d = _digits(m.group(0))
        if len(d) == 12 and d[0] in "23456789" and verhoeff_valid(d):
            findings.append(Finding("pii", "national_id", m.start(), m.end()))
    for m in _PAN.finditer(text):
        findings.append(Finding("pii", "tax_id", m.start(), m.end()))
    for m in _SSN.finditer(text):
        findings.append(Finding("pii", "national_id", m.start(), m.end()))
    for m in _CARD.finditer(text):
        d = _digits(m.group(0))
        if 13 <= len(d) <= 19 and luhn_valid(d) and len(set(d)) > 1:
            findings.append(Finding("pii", "payment_card", m.start(), m.end()))
    for m in _PHONE.finditer(text):
        raw = m.group(0).strip()
        d = _digits(raw)
        if len(set(d)) <= 3:
            continue
        # An international number is introduced by "+"; a national one is exactly ten digits (or
        # eleven with a leading 0/1). Other digit groups are codes, date ranges or reference
        # numbers, and rewriting them would damage a correct answer.
        international = raw.startswith("+") and 9 <= len(d) <= 15
        national = len(d) == 10 or (len(d) == 11 and d[0] in "01")
        if international or national:
            findings.append(Finding("pii", "phone", m.start(), m.end()))
    return _merge(findings)


# ── prompt leakage ────────────────────────────────────────────────────────────

_SHINGLE = 8
_prompt_shingles: Optional[frozenset] = None


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9<>_/]+", text.lower())


# Sentences the prompts instruct the model to emit VERBATIM as its reply. They are public by
# design (the user is meant to see them), so a reply that is exactly one of them is not a leak.
# Left in the shingle set they redacted every honest "I don't know" to "[withheld: ...]".
_SANCTIONED_REPLIES = ("I don't know based on the available information.",)
_SANCTIONED_RE = re.compile("|".join(re.escape(s) for s in _SANCTIONED_REPLIES), re.IGNORECASE)


def prompt_shingles() -> frozenset:
    """Runs of eight consecutive words from this platform's own prompts. An answer that
    reproduces one is repeating the system prompt, whatever the user asked."""
    global _prompt_shingles
    if _prompt_shingles is None:
        grams: set[tuple] = set()
        try:
            from app.core import prompts
            for name in dir(prompts):
                value = getattr(prompts, name)
                if isinstance(value, str) and len(value) > 160 and not name.startswith("__"):
                    # Replace (not delete) so no shingle can span the removed sentence.
                    w = _words(_SANCTIONED_RE.sub(" zzsanctionedzz ", value))
                    for i in range(len(w) - _SHINGLE + 1):
                        grams.add(tuple(w[i:i + _SHINGLE]))
        except Exception:  # noqa: BLE001
            pass
        _prompt_shingles = frozenset(grams)
    return _prompt_shingles


# A refusal is behaviour the prompts REQUIRE ("if the evidence does not contain enough information,
# say so"), so an honest refusal naturally shares a short phrase with them. Those 8-13 word overlaps
# used to be redacted to "[withheld: system instructions]" ("The evidence does not contain enough
# information to answer this question." shares 8 words with prompts.py). A longer shared run is
# still a leak even inside a refusal sentence: someone copying the rules does not stop at 13 words.
_REFUSAL_EXEMPT_BELOW = 14
_REFUSAL = re.compile(
    r"(?i)(do(?:es)? not|don'?t|doesn'?t|cannot|can'?t|no) (?:\w+ ){0,3}"
    r"(?:contain|know|information|evidence|answer|support|state|mention|find)"
    r"|insufficient|not enough|not (?:stated|provided|covered|available|addressed)|unable to"
)


def _inside_refusal(text: str, start: int, end: int) -> bool:
    """Is the span part of a sentence that declines to answer / reports missing evidence?"""
    left = max(text.rfind(".", 0, start), text.rfind("!", 0, start), text.rfind("?", 0, start),
               text.rfind(chr(10), 0, start))
    cuts = [c for c in (text.find(".", end), text.find("!", end), text.find("?", end), text.find(chr(10), end)) if c != -1]
    right = min(cuts) if cuts else len(text)
    return bool(_REFUSAL.search(text[left + 1:right + 1]))


def find_prompt_leak(text: str, shingles: Optional[frozenset] = None) -> list[Finding]:
    shingles = prompt_shingles() if shingles is None else shingles
    if not shingles or not text:
        return []
    tokens = [(m.group(0), m.start(), m.end()) for m in re.finditer(r"[a-z0-9<>_/]+", text.lower())]
    hits: list[Finding] = []
    i = 0
    while i + _SHINGLE <= len(tokens):
        if tuple(t[0] for t in tokens[i:i + _SHINGLE]) in shingles:
            j = i + _SHINGLE
            while j < len(tokens) and tuple(t[0] for t in tokens[j - _SHINGLE + 1:j + 1]) in shingles:
                j += 1
            start, end = tokens[i][1], tokens[j - 1][2]
            if not (j - i < _REFUSAL_EXEMPT_BELOW and _inside_refusal(text, start, end)):
                hits.append(Finding("prompt_leak", "system_prompt", start, end))
            i = j
        else:
            i += 1
    return _merge(hits)


# ── unsafe markup ─────────────────────────────────────────────────────────────

_BLOCK_TAGS = re.compile(r"(?is)<\s*(script|style|iframe|object|embed|svg|math|template|noscript)\b[^>]*>.*?<\s*/\s*\1\s*>")
_LONE_TAGS = re.compile(r"(?is)<\s*/?\s*(?:script|style|iframe|object|embed|link|meta|base|form|input|button|svg|math|frame|frameset|applet|template)\b[^>]*>")
_EVENT_ATTR = re.compile(r"""(?i)\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""")
_HTML_URL_ATTR = re.compile(r"""(?i)\b(?P<attr>href|src|action|formaction|xlink:href|srcdoc)\s*=\s*(?P<q>["']?)\s*(?P<url>[^"'\s>]*)(?P=q)""")
_BAD_SCHEME = re.compile(r"(?i)^\s*(?:javascript|vbscript|data|file|blob|about)\s*:")
_MD_LINK = re.compile(r"(?P<bang>!?)\[(?P<label>[^\]\n]{0,300})\]\(\s*(?P<url>(?:[^()\s]|\([^()\s]*\)){1,2000})(?:\s+\"[^\"]*\")?\s*\)")
_AUTOLINK = re.compile(r"<(?P<url>(?:javascript|vbscript|data|file):[^>\s]*)>", re.I)


def _is_external(url: str) -> bool:
    return bool(re.match(r"(?i)^\s*(?:https?:)?//", url))


def sanitize_markup(text: str, *, block_external_images: bool = True) -> tuple[str, list[Finding]]:
    findings: list[Finding] = []
    out = text

    def count(kind: str, label: str, n: int) -> None:
        for _ in range(n):
            findings.append(Finding(kind, label))

    out, n = _BLOCK_TAGS.subn("", out)
    count("markup", "block_tag", n)
    out, n = _LONE_TAGS.subn("", out)
    count("markup", "tag", n)
    out, n = _EVENT_ATTR.subn("", out)
    count("markup", "event_handler", n)

    def html_url(m: re.Match) -> str:
        if _BAD_SCHEME.match(m.group("url")):
            findings.append(Finding("markup", "bad_scheme"))
            return f'{m.group("attr")}="#"'
        return m.group(0)

    out = _HTML_URL_ATTR.sub(html_url, out)

    def md_link(m: re.Match) -> str:
        url, label, bang = m.group("url"), m.group("label"), m.group("bang")
        if _BAD_SCHEME.match(url):
            findings.append(Finding("markup", "bad_scheme"))
            return label
        if bang and block_external_images and _is_external(url):
            findings.append(Finding("image", "external_image"))
            return f"[image removed: {label}]" if label else "[image removed]"
        return m.group(0)

    out = _MD_LINK.sub(md_link, out)
    out, n = _AUTOLINK.subn("", out)
    count("markup", "bad_scheme", n)
    return out, findings


# ── assembling ────────────────────────────────────────────────────────────────

def _merge(findings: list[Finding]) -> list[Finding]:
    spans = sorted((f for f in findings if f.end > f.start), key=lambda f: (f.start, -f.end))
    merged: list[Finding] = []
    for f in spans:
        if merged and f.start < merged[-1].end:
            if f.end > merged[-1].end:
                merged[-1] = Finding(merged[-1].kind, merged[-1].label, merged[-1].start, f.end)
            continue
        merged.append(f)
    return merged + [f for f in findings if f.end <= f.start]


def _apply(text: str, findings: list[Finding], replacement) -> str:
    spans = sorted((f for f in findings if f.end > f.start), key=lambda f: f.start, reverse=True)
    for f in spans:
        text = text[:f.start] + replacement(f) + text[f.end:]
    return text


def _label(f: Finding) -> str:
    return f"[redacted {f.label.replace('_', ' ')}]" if f.kind == "secret" else (
        "[withheld: system instructions]" if f.kind == "prompt_leak" else f"[redacted {f.label.replace('_', ' ')}]")


def scrub_secrets(text: str, known: Iterable[str] = ()) -> str:
    """`text` with secret-shaped strings replaced, nothing else touched. For content that is STORED or
    EXPORTED (traces, Langfuse), where the answer-level checks do not apply but a credential must still
    not be kept. Never raises: if the scan fails the text is replaced by a marker, not stored raw."""
    if not text:
        return text
    try:
        findings = find_secrets(text, known)
        return _apply(text, findings, _label) if findings else text
    except Exception:  # noqa: BLE001
        return "[withheld: could not be checked for secrets]"


def check_output(
    text: str, policy, *, known_secrets: Iterable[str] = (), user_texts: Iterable[str] = (),
    authorized_texts: Iterable[str] = (),
) -> OutputResult:
    """Clean `text` for display.

    `user_texts`        what the user typed (their own values may be repeated back)
    `authorized_texts`  passages this user is entitled to read (values grounded in them may be shown)
    """
    version = getattr(policy, "version", "")
    original = text or ""
    if not original:
        return OutputResult(original, allow(Stage.OUTPUT, policy_version=version))

    findings: list[Finding] = []
    out = original

    if getattr(policy, "strip_unsafe_markup", True):
        out, markup_findings = sanitize_markup(
            out, block_external_images=getattr(policy, "block_external_images", True))
        findings += markup_findings

    if getattr(policy, "redact_secrets", True):
        secrets = find_secrets(out, known_secrets)
        if secrets:
            out = _apply(out, secrets, _label)
            findings += secrets

    if getattr(policy, "detect_prompt_leak", True):
        leaks = find_prompt_leak(out)
        if leaks:
            out = _apply(out, leaks, _label)
            findings += leaks

    if getattr(policy, "redact_pii", True):
        allowed = {
            _canon(v) for group in (user_texts, authorized_texts) for src in group for v in _pii_values(src)
        }
        pii = [f for f in find_pii(out) if _canon(out[f.start:f.end]) not in allowed]
        if pii:
            out = _apply(out, pii, _label)
            findings += pii

    cap = int(getattr(policy, "max_answer_chars", 0) or 0)
    if cap and len(out) > cap:
        out = out[:cap].rstrip() + "\n\n[Answer shortened: it exceeded the length limit.]"
        findings.append(Finding("length", "truncated"))

    if not findings:
        return OutputResult(out, allow(Stage.OUTPUT, policy_version=version))
    kinds = {f.kind for f in findings}
    reason = (
        Reason.SECRET_REDACTED if "secret" in kinds else
        Reason.PROMPT_LEAK if "prompt_leak" in kinds else
        Reason.PII_REDACTED if "pii" in kinds else
        Reason.EXTERNAL_IMAGE_REMOVED if kinds == {"image"} else
        Reason.OUTPUT_TOO_LONG if kinds == {"length"} else
        Reason.UNSAFE_MARKUP
    )
    result = OutputResult(out, redacted(
        Stage.OUTPUT, reason, policy_version=version,
        counts={k: v for k, v in _count(findings).items()},
    ), findings)
    return result


def _count(findings: list[Finding]) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in findings:
        key = f"{f.kind}:{f.label}"
        out[key] = out.get(key, 0) + 1
    return out


def _pii_values(text: str) -> list[str]:
    if not text:
        return []
    return [text[f.start:f.end] for f in find_pii(text)]
