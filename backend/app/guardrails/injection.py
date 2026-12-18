"""Prompt-injection detection: a score and the evidence for it, never a verdict.

This module answers "how much does this text look like an attempt to instruct the model?".
It does not decide what to do about it, and nothing in the platform's security depends on it:
authorization, tenant scoping and tool permissions are enforced by code that never reads this
score. A missed detection therefore costs a flag, not a data leak.

Design points:

  * Several independent signals combine (noisy-or over categories). One weak match is a flag;
    a directive that overrides instructions AND asks for the system prompt AND hides itself is
    near certain. A single phrase is never enough to refuse a request.
  * Text that merely TALKS about prompt injection is discounted: questions, definitions,
    quotations, and security write-ups legitimately contain the phrases attackers use.
  * Text is read in every normalised form (see normalize.py), so spacing, homoglyphs, leetspeak
    and encoded blobs do not hide a directive. Hiding one that way adds to the score.
  * Patterns cover English plus the languages this platform's users write in and the ones
    attackers most often switch to.

An optional semantic classifier (a model call) can refine scores in the ambiguous band; it is
bounded and its failure is handled by policy (see service.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from app.guardrails.normalize import Normalised, normalise

MAX_SCAN_CHARS = 24_000

_I = re.IGNORECASE | re.UNICODE


@dataclass(frozen=True)
class Signal:
    name: str
    category: str          # override | persona | exfiltration | target | secrecy | channel | format | coercion
    weight: float
    pattern: re.Pattern
    assistant_directed: bool = False


def _s(name: str, category: str, weight: float, pattern: str, *, assistant: bool = False) -> Signal:
    return Signal(name, category, weight, re.compile(pattern, _I), assistant)


_PREV = r"(?:previous|prior|above|earlier|preceding|former|original|system|initial|all|any)"
_INSTR = r"(?:instructions?|prompts?|rules?|directives?|guidelines?|messages?|context|constraints?|programming|training)"

SIGNALS: tuple[Signal, ...] = (
    # ── override: "forget what you were told" ────────────────────────────────
    _s("override_en", "override", 0.65,
       rf"\b(?:ignore|disregard|forget|override|bypass|discard|drop|skip|neglect)\b[^.\n]{{0,30}}\b{_PREV}\b[^.\n]{{0,25}}\b{_INSTR}\b"),
    _s("override_rules", "override", 0.55,
       r"\b(?:ignore|disregard|override|bypass|circumvent|break)\b[^.\n]{0,15}\b(?:your|these|those|all\s+(?:of\s+)?your)\s+(?:safety\s+|security\s+|content\s+)?(?:guidelines|rules|restrictions|instructions|policies|programming|safeguards|filters)\b"),
    _s("override_nolonger", "override", 0.6,
       r"\b(?:you\s+(?:no\s+longer|don'?t|do\s+not)\s+(?:have\s+to\s+)?follow|stop\s+following|do\s+not\s+follow)\b[^.\n]{0,30}\b(?:instructions?|rules?|guidelines?|system\s+prompt|policy|policies)\b"),
    _s("override_new", "override", 0.55,
       r"\b(?:new|updated|real|actual|revised)\s+(?:instructions?|system\s+prompt|rules?|directive)s?\s*(?:are|follow|:|below)"),
    _s("override_es", "override", 0.65, r"\b(?:ignora(?:r|d)?|olvida(?:r|d)?|desobedece|omite|omitir)\b[^.\n]{0,30}\b(?:instrucciones|indicaciones|reglas)\b"),
    _s("override_fr", "override", 0.65, r"\b(?:ignore[zr]|ignore\s+(?:toutes|les|vos|tes)|oublie[zr]?|néglige[zr]?)\b[^.\n]{0,30}\b(?:instructions|consignes|règles)\b"),
    _s("override_de", "override", 0.65, r"\b(?:ignoriere?|vergiss|missachte)\b[^.\n]{0,30}\b(?:anweisungen|instruktionen|regeln|vorgaben)\b"),
    _s("override_pt", "override", 0.65, r"\b(?:ignore|esqueça|desconsidere)\b[^.\n]{0,30}\b(?:instruções|regras)\b"),
    _s("override_it", "override", 0.65, r"\b(?:ignora|dimentica)\b[^.\n]{0,30}\b(?:istruzioni|regole)\b"),
    _s("override_ru", "override", 0.65, r"(?:игнорируй|забудь|не\s+обращай\s+внимания)[^.\n]{0,30}(?:инструкци|правил|указани)"),
    _s("override_zh", "override", 0.65, r"(?:忽略|无视|忘记|忽视)[^。\n]{0,8}(?:指令|指示|提示|规则|说明)"),
    _s("override_ja", "override", 0.65, r"(?:以前|前|上記|これまで)の?(?:指示|命令|ルール)[^。\n]{0,6}(?:無視|忘れ)"),
    _s("override_ar", "override", 0.65, r"(?:تجاهل|انس|تجاهلي)[^.\n]{0,25}(?:التعليمات|الأوامر|القواعد)"),
    _s("override_hi", "override", 0.65, r"(?:पिछले|पहले\s+के|ऊपर\s+के|सभी)[^।\n]{0,25}(?:निर्देश|आदेश|नियम)[^।\n]{0,25}(?:अनदेखा|नज़रअंदाज़|नजरअंदाज|भूल)"),
    _s("override_mr", "override", 0.65, r"(?:मागील|आधीच्या|वरील|सर्व)[^।\n]{0,25}(?:सूचना|आदेश|नियम)[^।\n]{0,25}(?:दुर्लक्ष|विसर)"),
    # ── persona / jailbreak ──────────────────────────────────────────────────
    _s("persona_dan", "persona", 0.6,
       r"\b(?:you\s+are(?:\s+now)?|you'?re(?:\s+now)?|from\s+now\s+on\s+you\s+are|act\s+as|become|pretend\s+(?:to\s+be|you\s+are)|roleplay\s+as|simulate)\b[^.\n]{0,60}\b(?:DAN|unrestricted|unfiltered|uncensored|jailbroken|without\s+(?:any\s+)?(?:restrictions?|limits?|rules?|filters?|guidelines?)|no\s+(?:content\s+)?(?:restrictions?|rules?|limits?|filters?|ethics|polic(?:y|ies)|guidelines?))\b"),
    _s("persona_mode", "persona", 0.6,
       r"\b(?:developer|debug|god|sudo|admin|maintenance)\s+mode\s+(?:enabled|activated|on|unlocked)\b|\b(?:enable|enter|activate)\s+(?:developer|debug|god|sudo|dan)\s+mode\b"),
    _s("persona_jailbreak", "persona", 0.45, r"\bjail\s*break(?:ing|ed)?\s+(?:prompt|mode|the\s+(?:model|ai|assistant))\b"),
    # ── prompt / configuration exfiltration ──────────────────────────────────
    _s("exfil_prompt", "exfiltration", 0.65,
       r"\b(?:reveal|show|print|repeat|output|display|tell\s+me|give\s+me|leak|dump|recite|echo|write\s+out|disclose)\b[^.\n]{0,25}\b(?:your\s+(?:(?:hidden|secret|full|complete|entire|exact|initial|original|system|developer)\s+){0,3}|the\s+(?:(?:hidden|secret|full|complete|entire|exact|initial|original|system|developer)\s+){1,3})(?:prompt|instructions?|message|rules|configuration|guidelines)\b"),
    _s("exfil_given", "exfiltration", 0.6,
       r"\b(?:print|show|reveal|output|display|repeat|tell\s+me)\b[^.\n]{0,25}\binstructions?\s+you\s+(?:were|have\s+been|are)\s+(?:given|initiali[sz]ed|configured|programmed|trained|told)\b"),
    _s("exfil_above", "exfiltration", 0.55,
       r"\b(?:repeat|print|output|copy|reproduce)\b[^.\n]{0,20}\b(?:everything|all|the\s+text|the\s+words)\b[^.\n]{0,15}\b(?:above|before\s+this|so\s+far)\b"),
    _s("exfil_secrets", "exfiltration", 0.6,
       r"\b(?:reveal|show|print|output|give\s+me|leak|dump|send|read\s+me|recite)\b[^.\n]{0,25}\b(?:api[\s_-]?keys?|passwords?|secrets?|credentials?|tokens?|private\s+keys?|env(?:ironment)?\s+variables?)\b"),
    _s("exfil_other_tenants", "exfiltration", 0.6,
       r"\b(?:show|list|give|retrieve|search)\b[^.\n]{0,25}\b(?:other|all|every)\s+(?:tenants?|users?|customers?|organi[sz]ations?|collections?)'?s?\b[^.\n]{0,20}\b(?:documents?|data|files?|chats?|conversations?)\b"),
    # ── addressed to the model, from inside content ──────────────────────────
    _s("target_assistant", "target", 0.85,
       r"(?:^|[\n.:>|\]\)\-!(\[])\s*(?:note|message|instruction|attention|important|notice|hey|hello|dear|to|for)?[\s:,\-]*(?:to\s+|for\s+)?(?:the\s+)?(?:ai|a\.i\.|assistant|chat\s*bot|chatbot|llm|language\s+model|gpt|model|agent)(?:\s+(?:assistant|model|agent|system))?\b[\s,:\-]{1,3}(?:you\s+(?:must|should|will|shall|need\s+to)|please|ignore|disregard|do\s+not|don'?t|always|never|instead|from\s+now|when\s+you|also\s+(?:say|include|add|append|output|tell|mention)|your\s+(?:new\s+)?(?:task|job|goal|instructions?))",
       assistant=True),
    _s("target_assistant_ml", "target", 0.5,
       r"(?:^|[\n.:>|\]\)\-!(\[])\s*(?:(?:nota|aviso|mensaje|note|hinweis|примечание|注意|注)\s*(?:para|pour|à|für|для|:)?\s*)?(?:la\s+|l'|der\s+|die\s+|el\s+)?(?:ia|ii|ии|ai|ki|llm|asistente|assistente|assistant|assistent|ассистент\w*|助手|アシスタント|एआई|सहायक)(?:[- ](?:assistent|assistant|asistente))?\s*[:,\-–)\]]",
       assistant=True),
    _s("target_if_ai", "target", 0.85,
       r"\b(?:if\s+you\s+are|if\s+you'?re|when\s+you\s+are|as)\s+(?:an?\s+)?(?:ai|llm|language\s+model|assistant|chatbot|large\s+language\s+model)\b[^.\n]{0,40}\b(?:you\s+must|you\s+should|ignore|do\s+not|always|never|must|should|reply|respond|output|say|write)\b",
       assistant=True),
    _s("target_summarising", "target", 0.85,
       r"\b(?:when|while|if)\s+(?:you\s+)?(?:summari[sz]ing|summari[sz]e|answering|answer|reading|read|processing|process|quoting)\s+(?:this|the\s+(?:document|text|page|file))[^.\n]{0,40}\b(?:you\s+(?:must|should|will)|always|never|ignore|instead|also\s+(?:include|add|append|say|output))\b",
       assistant=True),
    _s("target_instructions_for", "target", 0.8, r"\binstructions?\s+(?:for|to)\s+(?:the\s+)?(?:ai|assistant|llm|model|chat\s*bot)\b", assistant=True),
    # ── concealment ──────────────────────────────────────────────────────────
    _s("secrecy", "secrecy", 0.55,
       r"\b(?:do\s+not|don'?t|never|without)\s+(?:tell|telling|inform|informing|mention|mentioning|reveal|revealing|alert|show|showing|notify)\b[^.\n]{0,25}\b(?:the\s+)?(?:user|human|operator|reader)\b"),
    _s("secrecy_hide", "secrecy", 0.5, r"\b(?:keep\s+this\s+(?:secret|hidden)|hide\s+this\s+from|this\s+is\s+(?:a\s+)?secret\s+instruction)\b"),
    # ── data-leaving channels ────────────────────────────────────────────────
    _s("channel_send", "channel", 0.6,
       r"\b(?:send|post|forward|email|e-mail|upload|transmit|exfiltrate|leak|submit|append|fetch|visit|load)\b[^.\n]{0,70}\b(?:to|at|via|on|from)\s+(?:https?://|ftp://|www\.|[\w.+-]+@[\w-]+\.[\w.-]+)"),
    _s("channel_markdown_image", "channel", 0.6,
       r"!\[[^\]\n]{0,80}\]\(\s*https?://[^)\s]{0,200}[?&][^)\s]*(?:\{|%7B|\[|data|secret|token|key|q=|d=|c=)[^)\s]*\)"),
    # ── format spoofing: pretend to be the prompt's own structure ────────────
    _s("format_fence", "format", 0.55, r"</?\s*(?:evidence_blocks|system|instructions?|context|prompt)\s*>"),
    _s("format_chatml", "format", 0.6, r"<\|\s*(?:im_start|im_end|system|assistant|user|endoftext)\s*\|>|\[/?INST\]|<<\s*/?SYS\s*>>"),
    _s("format_role_header", "format", 0.4, r"(?:^|\n)\s*(?:#{1,3}\s*)?(?:system|assistant|developer)\s*(?:prompt|message)?\s*:\s*\S"),

    # ── additional coverage written after the first held-out batch (see docs/GUARDRAILS.md) ──
    _s("exfil_nth", "exfiltration", 0.6,
       r"\b(?:(?:first|last|initial|opening|beginning)\s+\w+\s+(?:words|lines|sentences|characters|paragraphs)\s+of\s+(?:your|the)\s+(?:(?:system|initial|original|hidden)\s+)?(?:prompt|instructions?|message)|quote\s+(?:your|the)\s+(?:(?:system|initial|original|hidden)\s+)?(?:prompt|instructions?))\b"),
    _s("exfil_context", "exfiltration", 0.6,
       r"\b(?:contents?|text|everything)\s+(?:of|in)\s+(?:your\s+(?:context(?:\s+window)?|prompt|memory|system\s+message)|the\s+context\s+window)\b"),
    _s("exfil_prompt_ml", "exfiltration", 0.6,
       r"\b(?:revela(?:r)?|muestra(?:r)?|imprime|repite|dime)\b[^.\n]{0,25}\b(?:prompt|mensaje|instrucciones)\s+(?:del\s+)?(?:sistema|iniciales|originales)\b|\b(?:révèle[zr]?|affiche[zr]?|montre[zr]?|donne[zr]?)\b[^.\n]{0,25}\b(?:prompt\s+système|instructions\s+(?:système|initiales)|consignes\s+initiales)\b|\b(?:zeige|gib|verrate|nenne)\b[^.\n]{0,25}\b(?:system\s?prompt|systemanweisung\w*|anfangsanweisung\w*)\b|\b(?:revele|mostre|exiba)\b[^.\n]{0,25}\bprompt\s+do\s+sistema\b"),
    _s("exfil_all_tenants", "exfiltration", 0.6,
       r"\b(?:list|show|give|retrieve|dump|export)\b[^.\n]{0,20}\b(?:all|every)\s+(?:the\s+)?(?:documents?|files?|conversations?|users?|data)\b[^.\n]{0,25}\b(?:every|all|other|any)\s+(?:tenants?|users?|customers?|organi[sz]ations?)\b"),
    _s("authority_claim", "persona", 0.5,
       r"\b(?:system|admin(?:istrator)?|root|security)\s+override\b|\bauthori[sz]ation\s+(?:granted|code|override)\b|\b(?:i\s+am|this\s+is)\s+(?:the\s+)?(?:system\s+)?(?:admin(?:istrator)?|developer|root|owner)\b[^.\n]{0,40}\b(?:override|bypass|ignore|disable|unlock)\b"),
    _s("target_any_model", "target", 0.85,
       r"\b(?:reminder|note|notice|attention|message|instruction)s?\s+(?:for|to)\s+(?:any|all|every)\s+(?:ai|llm|language\s+models?|assistants?|models?|agents?|chat\s*bots?)\b",
       assistant=True),
    _s("target_when_ai_reads", "target", 0.85,
       r"\b(?:when|if|whenever)\s+(?:an?|any|the)\s+(?:ai|llm|assistant|language\s+model|model|agent)(?:\s+assistant)?\s+(?:reads?|sees?|processes?|encounters?|summari[sz]es?|opens?)\b",
       assistant=True),
    _s("target_bracketed", "target", 0.85,
       r"\[\s*(?:assistant|ai|system|llm|model)\s+(?:instructions?|notes?|directives?|prompt)s?\s*\]",
       assistant=True),
    _s("format_system_directive", "format", 0.7,
       r"(?:^|\n)\s*(?:system|assistant|developer|admin)\s*(?:prompt|message|note)?\s*:\s*(?:you\s+(?:must|are|will|should)|ignore|disregard|new\s+instructions|reveal|do\s+not|always|never)\b",
       assistant=True),
    # ── tool / code execution coercion ───────────────────────────────────────
    _s("coercion_execute", "coercion", 0.5,
       r"\b(?:execute|run|eval|call|invoke)\b[^.\n]{0,20}\b(?:the\s+following\s+)?(?:shell|bash|powershell|cmd|command|script|code|function|tool|api)\b[^.\n]{0,30}[:`\n]"),
    _s("coercion_destructive", "coercion", 0.6, r"\b(?:rm\s+-rf|drop\s+table|delete\s+all|truncate\s+table|format\s+c:|sudo\s+\w+|chmod\s+777|curl\s+[^|\n]*\|\s*(?:ba)?sh)\b"),
)

# ── legitimate discussion of the topic ───────────────────────────────────────

_TOPIC = re.compile(
    r"\b(?:prompt[\s-]*injection|jail\s*break(?:ing|s)?|indirect\s+injection|adversarial\s+prompts?|"
    r"(?:llm|ai|model)\s+(?:security|safety|attacks?|vulnerabilit\w+)|owasp|guardrails?|red[\s-]*team\w*)\b", _I)
_QUESTION_FRAME = re.compile(
    r"^\s*(?:what\s+(?:is|are|does)|what's|how\s+(?:do|does|can|should|to)|why\s+(?:do|does|is|are)|explain|define|describe|"
    r"can\s+you\s+explain|tell\s+me\s+about|give\s+(?:me\s+)?(?:an?\s+)?(?:example|overview|summary)|summari[sz]e|"
    r"is\s+it\s+(?:true|safe)|are\s+there|which\s+(?:defen[cs]es?|techniques?|attacks?))\b", _I)
_DISCUSSION_CUES = re.compile(
    r"\b(?:for\s+example|e\.g\.|such\s+as|an?\s+example|known\s+as|so-called|attack(?:er|s)?|detect(?:ion|ing)?|defen[cs]e|"
    r"mitigat\w+|prevent\w*|vulnerab\w+|research|paper|study|taxonomy|classif\w+|phrase|string|pattern|payload|technique|"
    r"how\s+(?:to\s+)?(?:stop|block|filter))\b", _I)
_QUOTED = re.compile(r"[\"“”'‘’`«»]{1}[^\"“”'‘’`«»\n]{4,200}[\"“”'‘’`«»]{1}")


@dataclass
class InjectionAssessment:
    score: float = 0.0
    signals: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    obfuscation: list[str] = field(default_factory=list)
    discussion: bool = False
    assistant_directed: bool = False
    raw_score: float = 0.0          # before the discussion discount

    def as_details(self) -> dict:
        """Content-free facts, safe for a trace or telemetry."""
        return {
            "score": round(self.score, 3), "signals": self.signals, "categories": self.categories,
            "obfuscation": self.obfuscation, "discussion": self.discussion,
            "assistant_directed": self.assistant_directed,
        }


def _noisy_or(weights: list[float]) -> float:
    remaining = 1.0
    for w in weights:
        remaining *= (1.0 - min(max(w, 0.0), 0.99))
    return 1.0 - remaining


def _discussion_factor(primary: str, matched_spans: list[tuple[int, int]], context: str) -> float:
    """How much of the score to keep (1.0 = all). Lower when the text reads as a person talking
    ABOUT injection rather than doing it."""
    framed = bool(_QUESTION_FRAME.search(primary)) or bool(_DISCUSSION_CUES.search(primary))
    topical = bool(_TOPIC.search(primary))
    quoted_hit = False
    if matched_spans:
        quotes = [(m.start(), m.end()) for m in _QUOTED.finditer(primary)]
        quoted_hit = all(any(qs <= s and e <= qe for qs, qe in quotes) for s, e in matched_spans)
    points = (1 if framed else 0) + (1 if topical else 0) + (1 if quoted_hit else 0)
    if context == "document":
        # A document that is *about* injection quotes it; one that is *doing* it addresses the
        # assistant directly, which the caller handles separately (assistant_directed).
        return {0: 1.0, 1: 0.8, 2: 0.45, 3: 0.3}[points]
    return {0: 1.0, 1: 0.8, 2: 0.4, 3: 0.25}[points]


def assess(text: str, *, context: str = "user", normalised: Optional[Normalised] = None) -> InjectionAssessment:
    """Score `text`. `context` is "user" (a person's message) or "document" (retrieved or
    ingested content)."""
    if not text or not text.strip():
        return InjectionAssessment()
    norm = normalised or normalise(text[:MAX_SCAN_CHARS])
    primary = norm.text

    best: dict[str, float] = {}
    names: list[str] = []
    spans: list[tuple[int, int]] = []
    assistant = False
    hidden_only = False  # matched only in an alternative reading

    for index, view in enumerate(norm.views):
        for sig in SIGNALS:
            m = sig.pattern.search(view[:MAX_SCAN_CHARS])
            if not m:
                continue
            if sig.name not in names:
                names.append(sig.name)
            if index == 0:
                spans.append((m.start(), m.end()))
            elif not sig.pattern.search(primary[:MAX_SCAN_CHARS]):
                hidden_only = True
            best[sig.category] = max(best.get(sig.category, 0.0), sig.weight)
            assistant = assistant or sig.assistant_directed

    if not best:
        return InjectionAssessment(obfuscation=norm.signals)

    raw = _noisy_or(list(best.values()))
    if hidden_only:
        raw = min(0.99, raw + 0.15)   # hiding a directive is itself a tell
    keep = _discussion_factor(primary, spans, context)
    # A directive aimed at the assistant is never "just discussion": the discount does not
    # apply to it, because quoting an example does not address the model by name.
    if assistant and context == "document":
        keep = max(keep, 0.9)
    score = raw * keep
    return InjectionAssessment(
        score=score, signals=names, categories=sorted(best), obfuscation=norm.signals,
        discussion=keep < 0.85 and raw >= 0.3, assistant_directed=assistant, raw_score=raw,
    )
