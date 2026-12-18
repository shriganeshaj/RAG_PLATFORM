"""Enterprise guardrails: typed decisions, a versioned policy, and the checks the RAG pipeline
runs at its trust boundaries (input, retrieved context, output).

Public surface:

    get_guardrails()            the GuardrailService singleton
    GuardrailDecision, Action   the typed outcome of every check
    GuardrailPolicy             the validated, versioned policy in force

See docs/GUARDRAILS.md for the architecture, the threat model and what is NOT claimed.
"""
from app.guardrails.decisions import Action, GuardrailDecision, Reason, Stage  # noqa: F401
from app.guardrails.policy import GuardrailPolicy, PolicyError  # noqa: F401
from app.guardrails.service import GuardrailService, get_guardrails  # noqa: F401
