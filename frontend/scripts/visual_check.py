"""Render the workspace against MOCKED API data and save screenshots.

Used to compare the interface with the design it was built from, and to drive one full
question -> streamed answer -> evidence/trace flow in a real browser (the unit tests run in
jsdom and cannot see layout). Nothing here touches a real backend.

    npm run dev -- --port 5199          # in another terminal
    python scripts/visual_check.py      # writes frontend/scripts/shots/*.png

Needs: pip install playwright (uses the installed Chrome via channel='chrome').
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://localhost:5199"
OUT = Path(__file__).resolve().parent / "shots"
OUT.mkdir(exist_ok=True)

NOW = time.time()
USER = {
    "user_id": "u1", "email": "ganesha@mkcl.org", "display_name": "Ganesha Jibhakate", "tenant_id": "acme_corporation",
    "role": "admin", "is_admin": True, "created_at": "2026-01-01T00:00:00Z", "last_active_at": "2026-10-20T10:00:00Z",
}
COLLECTIONS = [
    {"id": "c1", "name": "MKCL Knowledge Base", "description": "", "document_count": 12, "tenant_id": "acme_corporation",
     "visibility": "tenant", "owner_user_id": "u1", "created_at": NOW},
    {"id": "c2", "name": "HR Policies", "description": "", "document_count": 4, "tenant_id": "acme_corporation",
     "visibility": "private", "owner_user_id": "u1", "created_at": NOW},
    {"id": "c3", "name": "Finance and Procurement", "description": "", "document_count": 9, "tenant_id": "acme_corporation",
     "visibility": "tenant", "owner_user_id": "u1", "created_at": NOW},
    {"id": "c4", "name": "AI", "description": "", "document_count": 1, "tenant_id": "acme_corporation",
     "visibility": "restricted", "owner_user_id": "u1", "created_at": NOW},
]
DOCS = [
    {"id": "d1", "collection_id": "c1", "filename": "Multilingual Dataset Collection.pdf", "status": "ready", "page_count": 18},
    {"id": "d2", "collection_id": "c1", "filename": "Enterprise RAG Architecture.pdf", "status": "ready", "page_count": 24},
    {"id": "d3", "collection_id": "c1", "filename": "RAG Evaluation Framework.pdf", "status": "ready", "page_count": 16},
    {"id": "d4", "collection_id": "c1", "filename": "Marathi NLP Resources.docx", "status": "ready", "page_count": 12},
    {"id": "d5", "collection_id": "c1", "filename": "Government Schemes Guide.pdf", "status": "ready", "page_count": 30},
] + [
    {"id": f"d{i}", "collection_id": "c1", "filename": f"{name}.pdf", "status": "ready", "page_count": 8 + i}
    for i, name in enumerate(["7 Patterns Guide", "MLOps Handbook", "Prompt Engineering Notes", "Vector Database Comparison",
                              "Chunking Strategies", "Reranking Benchmarks", "Observability Playbook"], start=6)
]
def ago(hours):
    t = NOW - hours * 3600
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
CONVERSATIONS = {"total": 5, "conversations": [
    {"id": "k1", "title": "Explain RAG architecture", "updated_at": ago(0.05), "message_count": 4},
    {"id": "k2", "title": "Multilingual dataset collection", "updated_at": ago(26), "message_count": 2},
    {"id": "k3", "title": "Evaluation metrics in RAG", "updated_at": ago(50), "message_count": 6},
    {"id": "k4", "title": "Prompt injection defense", "updated_at": ago(74), "message_count": 2},
    {"id": "k5", "title": "Hybrid retrieval tuning", "updated_at": ago(120), "message_count": 8},
    {"id": "k6", "title": "Summarize \"mlops.pdf\"", "updated_at": ago(150), "message_count": 2},
    {"id": "k7", "title": "hi", "updated_at": ago(170), "message_count": 2},
    {"id": "k8", "title": "hi", "updated_at": ago(171), "message_count": 2},
]}
SUMMARY = {
    "total_queries": 42, "allowed": 38, "blocked": 4, "avg_context_precision": 0.89, "avg_context_recall": 0.87,
    "avg_faithfulness": 0.94, "avg_answer_relevance": 0.91, "avg_hit_rate": 0.96, "avg_mrr": 0.88, "avg_ndcg": 0.9,
    "block_rate": 0.095, "hallucination_rate": 0.03, "avg_retrieval_score": 0.71, "indexed_documents": 5,
    "avg_chunk_size_chars": 812.0, "error_rate": 0.0, "p90_retrieval_ms": 520.0, "p95_retrieval_ms": 610.0,
    "p90_generation_ms": 2100.0, "p95_generation_ms": 2600.0,
    "p90_evaluation_ms": 1820.0, "p95_evaluation_ms": 3240.0, "trend_window_days": 7,
    "p90_evaluation_ms_recent": 1820.0, "p95_evaluation_ms_recent": 3240.0,
    "p90_evaluation_ms_previous": 2068.0, "p95_evaluation_ms_previous": 3522.0,
}
SOURCES = [
    ("Multilingual Dataset Collection.pdf", 8, "2.3", 0.92, "For Marathi and Hindi, we curated parallel datasets from government portals, MKCL e-content, and public domain"),
    ("Enterprise RAG Architecture.pdf", 12, "3.1", 0.87, "Our architecture uses hybrid retrieval (BM25 + BGE embeddings) followed by cross-encoder reranking and grounded"),
    ("RAG Evaluation Framework.pdf", 5, "1.2", 0.78, "We evaluate using Faithfulness, Context Precision, Context Recall, Answer Relevance, and Citation Alignment using Ragas"),
    ("Marathi NLP Resources.docx", 6, "2.1", 0.64, "Stopword lists, morphological analyzers and transliteration rules are critical for effective retrieval"),
    ("Government Schemes Guide.pdf", 18, "4.2", 0.58, "Schemes under MSDE and ITI programs across Maharashtra are administered through MKCL's digital platform"),
]
TRACE_ID = "trace_a1b2c3d48f3a1c7e"
GUARDRAIL_POLICY = {
    "version": "1.0-3fa91c2e", "master_switch": True, "tenant_id": "acme_corporation",
    "policy": {"enabled": True, "redact_secrets": True, "recheck_chunk_authorization": True, "max_query_chars": 8000,
               "max_query_tokens": 2000, "injection_action": "flag", "chunk_injection_action": "quarantine",
               "stream_policy": "provisional", "redact_pii": True, "block_external_images": True, "guard_timeout_seconds": 2.0},
    "locked": ["enabled", "redact_secrets", "recheck_chunk_authorization"],
    "tenant_tunable": {"max_query_chars": "stricter-lower", "max_query_tokens": "stricter-lower", "injection_action": ["flag", "reject"],
                       "chunk_injection_action": ["flag", "quarantine"], "stream_policy": ["provisional", "buffered"],
                       "redact_pii": "stricter-on", "block_external_images": "stricter-on"},
    "overrides": {"platform": {}, "tenant": {}},
}
GUARDRAIL_SUMMARY = {"window_days": 7, "by_action": {"REJECT": 3, "ABSTAIN": 1, "ALLOW_WITH_REDACTION": 6},
                     "by_reason": {"secret_redacted": 4, "query_too_long": 3, "pii_redacted": 2, "chunk_injection_quarantined": 1},
                     "reviewed": {"true_positive": 2, "false_positive": 1}, "false_positive_rate_reviewed": 0.3333, "guard_errors": 0}
GUARDRAIL_EVENTS = [
    {"id": 3, "ts": "2026-10-20T09:12:00", "stage": "output", "action": "ALLOW_WITH_REDACTION", "effective": "ALLOW_WITH_REDACTION", "reason": "secret_redacted", "policy_version": "1.0-3fa91c2e", "review": ""},
    {"id": 2, "ts": "2026-10-20T08:40:00", "stage": "context", "action": "ALLOW_WITH_REDACTION", "effective": "ALLOW_WITH_REDACTION", "reason": "chunk_injection_quarantined", "policy_version": "1.0-3fa91c2e", "review": "true_positive"},
    {"id": 1, "ts": "2026-10-19T17:05:00", "stage": "input", "action": "REJECT", "effective": "REJECT", "reason": "query_too_long", "policy_version": "1.0-3fa91c2e", "review": ""},
]


def span(start, ms, data=None):
    return {"name": "x", "start_ts": start, "end_ts": start + ms / 1000, "data": data or {}}


TRACE = {
    "trace_id": TRACE_ID, "query": "q", "collection_id": "c1", "mode": "async", "created_at": NOW,
    "answer": "RAG retrieves relevant passages, then generates a grounded answer.", "blocked": False, "user_id": "u1",
    "versions": {"generator_model": "google/gemma-4-E4B-it", "embedding_model": "BAAI/bge-m3"},
    "metrics": {"faithfulness": 0.94, "context_precision": 0.89, "context_recall": 0.87, "answer_relevance": 0.91,
                "hit_rate": 1, "mrr": 1, "ndcg": 1},
    "mcp_decision": {"allow": True, "reason": "ok"},
    "spans": {
        "query_classification": span(NOW, 20, {"query_class": "factual"}), "spellcheck": span(NOW, 50),
        "retrieval": span(NOW, 480, {"strategy": "hybrid_rrf"}), "rerank": span(NOW, 560, {"final_count": 5, "candidates_in": 15}),
        "generation": span(NOW, 1120), "evaluation": span(NOW, 610),
    },
}


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def stream_body():
    sources = [{
        "document_id": f"d{i + 1}", "document_name": s[0], "page_number": s[1], "section_no": s[2], "chunk_id": f"ch{i}",
        "snippet": s[4], "node_type": "text", "evidence_id": None, "relevance": s[3], "entities": [],
    } for i, s in enumerate(SOURCES)]
    parts = [
        sse("meta", {"trace_id": TRACE_ID}),
        sse("plan", {"stages": ["retrieval", "rerank", "generation", "evaluation", "mcp_gate"]}),
        sse("stage", {"stage": "retrieval", "status": "done"}), sse("stage", {"stage": "rerank", "status": "done"}),
        sse("sources", {"sources": sources}),
        sse("delta", {"text": "**Retrieval-Augmented Generation (RAG)** retrieves the passages most relevant to a question "}),
        sse("delta", {"text": "from your documents, then writes an answer grounded in them [1][2]. "}),
        sse("delta", {"text": "Every answer is scored and gated before delivery."}),
    ] + ([sse("delta", {"text": "\n\n" + "\n".join(f"- **Point {i}:** retrieval, reranking and grounded generation each add something different to the final answer [1][2]." for i in range(1, 14))})] if os.environ.get("LONG") else []) + [
        sse("stage", {"stage": "generation", "status": "done"}),
        sse("done", {"trace_id": TRACE_ID, "answer_length": 180, "top_relevance": 0.92, "citation_check": {"markers": 2, "removed": 0}}),
    ]
    return "".join(parts)


def install_mocks(page):
    def handle(route, request):
        url = request.url
        path = re.sub(r"^http://localhost:5199", "", url).split("?")[0]
        method = request.method

        def ok(body, status=200, ctype="application/json"):
            route.fulfill(status=status, content_type=ctype, body=body if isinstance(body, str) else json.dumps(body))

        if path == "/api/auth/me": return ok(USER)
        if path == "/api/health": return ok({"status": "ok"})
        if path == "/api/collections": return ok(COLLECTIONS)
        if path == "/api/documents": return ok(DOCS)
        if path == "/api/conversations" and method == "GET": return ok(CONVERSATIONS)
        if path == "/api/conversations" and method == "POST": return ok({"id": "k9", "title": "Explain RAG", "updated_at": ago(0), "message_count": 2})
        if path.startswith("/api/conversations/") and method in ("PUT", "GET"): return ok({"id": "k9", "title": "Explain RAG", "updated_at": ago(0), "message_count": 2, "messages": []})
        if path == "/api/metrics/summary": return ok(SUMMARY)
        if path == "/api/admin/capabilities":
            return ok({"role": "admin", "tenant_id": "acme_corporation", "scope": "tenant", "can": {
                "manage_users": True, "assign_roles": ["user", "viewer", "manager"], "view_audit": True, "manage_documents": True,
                "view_platform_telemetry": False, "view_config": False}})
        if path == "/api/mcp/thresholds": return ok({"context_precision_min": 0.5, "faithfulness_min": 0.6})
        if path == "/api/mcp/stats": return ok({"total": 42, "allowed": 38, "blocked": 4, "block_rate": 0.095})
        if path == "/api/guardrails/policy": return ok(GUARDRAIL_POLICY)
        if path == "/api/guardrails/summary": return ok(GUARDRAIL_SUMMARY)
        if path == "/api/guardrails/events": return ok(GUARDRAIL_EVENTS)
        if path == "/api/progress": return ok([])
        if path == "/api/chat/stream": return ok(stream_body(), ctype="text/event-stream")
        if path == f"/api/traces/{TRACE_ID}": return ok(TRACE)
        return ok({}, 404)

    # Anchored: the bare glob would also swallow /src/api/client.js.
    page.route(re.compile(r"^http://localhost:5199/api/"), handle)


def main():
    theme = sys.argv[1] if len(sys.argv) > 1 else "light"
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        vw, vh = (int(v) for v in os.environ.get("VP", "1536x1024").split("x"))
        ctx = browser.new_context(viewport={"width": vw, "height": vh}, device_scale_factor=1)
        ctx.add_init_script(f"localStorage.setItem('rag_theme','{theme}')")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        install_mocks(page)

        page.goto(f"{BASE}/chat")
        page.wait_for_selector("[data-test=welcome]", timeout=20000)
        page.wait_for_selector("[data-test=stat-p90]", timeout=10000)
        page.wait_for_timeout(600)
        page.screenshot(path=str(OUT / f"01-empty-{theme}.png"))

        # one real question through the streaming path
        page.fill("#chat-input", "Explain RAG architecture")
        page.click("[data-test=send-more]")
        page.wait_for_selector("[data-test=length-menu]")
        page.screenshot(path=str(OUT / f"02-send-menu-{theme}.png"))
        page.click("[data-test=length-menu] button:has-text('Brief')")
        page.wait_for_selector(".bot-answer", timeout=15000)
        page.wait_for_selector("[data-test=trace-status]:has-text('Success')", timeout=20000)
        page.wait_for_timeout(500)
        page.screenshot(path=str(OUT / f"03-answer-{theme}.png"))

        page.click("[data-test=ev-tab-trace]")
        page.wait_for_timeout(200)
        page.screenshot(path=str(OUT / f"04-evidence-trace-{theme}.png"))
        page.click("[data-test=ev-tab-details]")
        page.wait_for_timeout(200)
        page.screenshot(path=str(OUT / f"05-evidence-details-{theme}.png"))

        page.click("[data-test=evidence-toggle]")
        page.wait_for_timeout(250)
        page.screenshot(path=str(OUT / f"11-evidence-closed-{theme}.png"))
        page.click("[data-test=evidence-toggle]")
        page.wait_for_timeout(250)

        page.click("[data-test=collection-select]")
        page.wait_for_selector("[data-test=collection-menu]")
        page.screenshot(path=str(OUT / f"08-kb-menu-{theme}.png"))
        page.keyboard.press("Escape")
        page.click("[data-test=doc-item]:nth-child(1)")
        page.wait_for_timeout(200)
        page.screenshot(path=str(OUT / f"09-doc-scoped-{theme}.png"))
        page.click("[data-test=trace-toggle]")
        page.wait_for_timeout(200)
        page.screenshot(path=str(OUT / f"10-trace-toggled-{theme}.png"))

        page.click("[data-test=user-card]")
        page.wait_for_timeout(200)
        page.screenshot(path=str(OUT / f"06-user-menu-{theme}.png"))
        page.keyboard.press("Escape")
        page.click("[data-test=collapse]")
        page.wait_for_timeout(400)
        page.screenshot(path=str(OUT / f"07-collapsed-{theme}.png"))
        page.click("[data-test=tenant-btn]")
        page.wait_for_timeout(250)
        page.screenshot(path=str(OUT / f"12-collapsed-tenant-popover-{theme}.png"))

        browser.close()
        real = [e for e in errors if "favicon" not in e]
        print("console/page errors:", real or "none")
        return 1 if real else 0


if __name__ == "__main__":
    sys.exit(main())
