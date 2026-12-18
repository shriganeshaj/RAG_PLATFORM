"""A mock OpenAI-compatible model + embedding endpoint that OBSERVES what the platform does to it.

Used by the multi-worker and load tests, never in production. Real model endpoints cannot tell you whether
the application's limits held or whether a cancelled request really stopped; this one counts:

  * `max_active`      the most requests in flight at the same instant (per purpose and overall) -- the
                      number a cross-worker concurrency limit has to keep under its cap;
  * `client_disconnects`  requests whose caller hung up before the reply was sent -- cancellation seen
                      from the PROVIDER's side (this is what a serving engine does when a socket closes);
  * `arrivals` / `completed` per purpose -- duplicate or retried work shows up as extra arrivals.

Behaviour is configured by environment (so a harness can start variants) and can be changed at runtime:

  MOCK_FLOOR_MS         fixed latency of every request (gateway + queue floor)            default 200
  MOCK_TOKENS_PER_S     decode speed of one stream                                         default 60
  MOCK_ENGINE_SLOTS     requests the "engine" serves in parallel; extra ones queue          default 8
  MOCK_FAIL_RATE        fraction answered with HTTP 500                                     default 0
  MOCK_HANG_PURPOSES    comma list of purposes that never answer (to test deadlines)        default ""

  GET  /stats           counters above          POST /stats/reset    zero them
  POST /control         JSON body: any of the settings above (lowercase names) to change them live

Replies are shaped so the platform's parsers accept them: rerank gets a score list of the right length,
judges get the union of the keys the evaluators read, follow-ups get a suggestion list, generation gets a
short cited answer (streamed if asked).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()

CFG = {
    "floor_ms": float(os.environ.get("MOCK_FLOOR_MS", 200)),
    "tokens_per_s": float(os.environ.get("MOCK_TOKENS_PER_S", 60)),
    "engine_slots": int(os.environ.get("MOCK_ENGINE_SLOTS", 8)),
    "fail_rate": float(os.environ.get("MOCK_FAIL_RATE", 0)),
    "hang_purposes": [p for p in os.environ.get("MOCK_HANG_PURPOSES", "").split(",") if p],
    # "generation=4000,judge=1500": a different floor for one kind of call (overrides floor_ms)
    "floor_by_purpose": {
        k: float(v) for k, v in (kv.split("=") for kv in os.environ.get("MOCK_FLOOR_BY_PURPOSE", "").split(",") if "=" in kv)
    },
}
_engine: asyncio.Semaphore | None = None


def engine() -> asyncio.Semaphore:
    global _engine
    if _engine is None:
        _engine = asyncio.Semaphore(CFG["engine_slots"])
    return _engine


class Stats:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Zero the COUNTERS. Never the live gauges: requests still in flight when this is called will `leave`
        later, and zeroing `active` here drove it negative and made `max_active` under-count (found in the load
        test). The maxima restart from what is in flight right now."""
        self.arrivals: dict[str, int] = {}
        self.completed: dict[str, int] = {}
        self.disconnects: dict[str, int] = {}
        self.errors: dict[str, int] = {}
        self.active = getattr(self, "active", 0)
        self.active_by: dict[str, int] = dict(getattr(self, "active_by", {}))
        self.max_active = self.active
        self.max_active_by: dict[str, int] = dict(self.active_by)
        self.latencies_ms: list[float] = []
        self.started = time.time()

    def enter(self, purpose: str) -> None:
        self.arrivals[purpose] = self.arrivals.get(purpose, 0) + 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.active_by[purpose] = self.active_by.get(purpose, 0) + 1
        self.max_active_by[purpose] = max(self.max_active_by.get(purpose, 0), self.active_by[purpose])

    def leave(self, purpose: str) -> None:
        self.active -= 1
        self.active_by[purpose] = self.active_by.get(purpose, 1) - 1

    def snapshot(self) -> dict:
        lat = sorted(self.latencies_ms)
        pick = lambda q: round(lat[min(len(lat) - 1, int(q * (len(lat) - 1)))], 1) if lat else None  # noqa: E731
        return {
            "arrivals": self.arrivals, "completed": self.completed, "client_disconnects": self.disconnects,
            "errors": self.errors, "active": self.active, "max_active": self.max_active,
            "max_active_by_purpose": self.max_active_by, "latency_ms": {"p50": pick(0.5), "p95": pick(0.95)},
            "total_arrivals": sum(self.arrivals.values()), "config": CFG,
        }


STATS = Stats()


def classify(body: dict) -> str:
    """Which platform component sent this? Inferred from its system prompt."""
    if body.get("stream"):
        return "generation"                  # only the answer itself is streamed
    msgs = body.get("messages") or []
    system = next((m.get("content") for m in msgs if m.get("role") == "system"), "") or ""
    if isinstance(system, list):
        system = " ".join(p.get("text", "") for p in system if isinstance(p, dict))
    s = system.lower()
    if "relevance ranker" in s:
        return "rerank"
    if "evaluation judge" in s:
        return "judge"
    if "follow-up questions" in s:
        return "followups"
    if "claim" in s and "verif" in s:
        return "claim_verify"
    if "extract" in s and "claim" in s:
        return "claim_extract"
    if "spell" in s or "typo" in s:
        return "spellcheck"
    return "generation"


def last_user_text(body: dict) -> str:
    msgs = [m for m in (body.get("messages") or []) if m.get("role") == "user"]
    if not msgs:
        return ""
    c = msgs[-1].get("content")
    if isinstance(c, list):
        return " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return c or ""


def reply_for(purpose: str, body: dict) -> str:
    text = last_user_text(body)
    if purpose == "rerank":
        n = len(re.findall(r"(?m)^\[(\d+)\]", text)) or 1
        return json.dumps({"scores": [round(max(0.05, 0.95 - i * 0.04), 2) for i in range(n)]})
    if purpose == "judge":
        n = len(re.findall(r"(?m)^\s*\[?(\d+)[\]\.:]", text)) or 5
        return json.dumps({
            "relevance_array": [True] * min(n, 30), "recall_score": 0.9, "supported_claims": 4, "total_claims": 4,
            "relevance_score": 0.9, "correctness_score": 0.9,
        })
    if purpose == "followups":
        return json.dumps({"followups": ["Can you give an example?", "How is this measured?"]})
    return "The documents describe this in several places [1][2]. In summary, the answer is supported by the retrieved passages."


async def serve(request: Request, body: dict, purpose: str):
    """Hold the request for the modelled latency, polling for a hang-up, then answer."""
    started = time.monotonic()
    STATS.enter(purpose)
    try:
        if purpose in CFG["hang_purposes"]:
            while True:
                if await request.is_disconnected():
                    STATS.disconnects[purpose] = STATS.disconnects.get(purpose, 0) + 1
                    return None
                await asyncio.sleep(0.02)
        async with engine():
            text = reply_for(purpose, body)
            n_tokens = max(1, min(int(body.get("max_tokens") or 256), len(text.split()) + 8))
            floor = CFG["floor_by_purpose"].get(purpose, CFG["floor_ms"]) / 1000.0
            total = floor + (n_tokens / max(1.0, CFG["tokens_per_s"]))
            if body.get("stream"):
                total = floor                               # the floor is the time to first token
            end = time.monotonic() + total
            while time.monotonic() < end:
                if await request.is_disconnected():
                    STATS.disconnects[purpose] = STATS.disconnects.get(purpose, 0) + 1
                    return None
                await asyncio.sleep(0.02)
            import random

            if random.random() < CFG["fail_rate"]:
                STATS.errors[purpose] = STATS.errors.get(purpose, 0) + 1
                return JSONResponse({"error": "mock failure"}, status_code=500)
            return text
    finally:
        STATS.leave(purpose)
        STATS.latencies_ms.append((time.monotonic() - started) * 1000.0)


async def handle(request: Request):
    body = await request.json()
    purpose = request.headers.get("x-mock-purpose") or classify(body)
    if body.get("stream"):
        return await stream_response(request, body, purpose)
    result = await serve(request, body, purpose)
    if result is None:
        return JSONResponse({"error": "client went away"}, status_code=499)
    if isinstance(result, JSONResponse):
        return result
    STATS.completed[purpose] = STATS.completed.get(purpose, 0) + 1
    ptoks = sum(len(str(m.get("content", "")).split()) for m in body.get("messages", []))
    return {
        "id": "mock", "object": "chat.completion", "model": body.get("model", "mock"),
        "choices": [{"index": 0, "message": {"role": "assistant", "content": result}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": ptoks, "completion_tokens": len(result.split()), "total_tokens": ptoks + len(result.split())},
    }


async def stream_response(request: Request, body: dict, purpose: str):
    STATS.enter(purpose)
    started = time.monotonic()

    async def gen():
        finished = False
        try:
            if purpose in CFG["hang_purposes"]:
                while True:
                    await asyncio.sleep(0.05)
            async with engine():
                await asyncio.sleep(CFG["floor_by_purpose"].get(purpose, CFG["floor_ms"]) / 1000.0)
                text = reply_for(purpose, body)
                for word in text.split(" "):
                    if await request.is_disconnected():
                        return
                    chunk = {"choices": [{"index": 0, "delta": {"content": word + " "}, "finish_reason": None}]}
                    yield f"data: {json.dumps(chunk)}\n\n"
                    await asyncio.sleep(1.0 / max(1.0, CFG["tokens_per_s"]))
                final = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 50, "completion_tokens": len(text.split()), "total_tokens": 50 + len(text.split())}}
                yield f"data: {json.dumps(final)}\n\n"
                yield "data: [DONE]\n\n"
                finished = True
        finally:
            STATS.leave(purpose)
            STATS.latencies_ms.append((time.monotonic() - started) * 1000.0)
            if finished:
                STATS.completed[purpose] = STATS.completed.get(purpose, 0) + 1
            else:
                STATS.disconnects[purpose] = STATS.disconnects.get(purpose, 0) + 1

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/")
async def root(request: Request):
    return await handle(request)


@app.post("/v1/chat/completions")
async def chat(request: Request):
    return await handle(request)


@app.get("/v1/models")
async def models():
    return {"data": [{"id": "mock-model", "max_model_len": 8192}]}


@app.post("/embed")
async def embed(request: Request):
    body = await request.json()
    digest = hashlib.sha256((body.get("text") or "").encode()).digest()
    raw = [((digest[i % 32] / 255.0) - 0.5) for i in range(1024)]
    norm = sum(x * x for x in raw) ** 0.5 or 1.0
    await asyncio.sleep(0.02)
    return {"embedding": [x / norm for x in raw]}


@app.get("/stats")
async def stats():
    return STATS.snapshot()


@app.post("/stats/reset")
async def reset():
    STATS.reset()
    return {"ok": True}


@app.post("/control")
async def control(request: Request):
    global _engine
    patch = await request.json()
    for k, v in patch.items():
        if k in CFG:
            CFG[k] = v
    _engine = None
    return CFG
