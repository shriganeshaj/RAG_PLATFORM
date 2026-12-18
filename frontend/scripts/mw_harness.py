"""Start the REAL application with several uvicorn workers against a mock model endpoint, and talk to it.

Shared by scripts/multiworker_check.py and scripts/load_test.py. Everything runs on a COPY of a data
directory with its own throwaway application database and its own Redis key prefix, so nothing of a live
deployment is touched. Windows-safe: workers are separate spawned processes; teardown kills the whole tree.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

import httpx

BACKEND = Path(__file__).resolve().parent.parent
REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6380/14")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def kill_tree(proc: subprocess.Popen) -> None:
    try:
        import psutil

        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            try:
                child.kill()
            except Exception:  # noqa: BLE001
                pass
        parent.kill()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def wait_http(url: str, timeout: float = 180.0, ok=lambda r: r.status_code == 200) -> None:
    end = time.time() + timeout
    last = ""
    while time.time() < end:
        try:
            if ok(httpx.get(url, timeout=3)):
                return
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(0.5)
    raise RuntimeError(f"{url} not ready: {last}")


class Mock:
    def __init__(self, **env) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        full = {**os.environ, "PYTHONIOENCODING": "utf-8", **{k: str(v) for k, v in env.items()}}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "mock_llm_server:app", "--app-dir", str(BACKEND / "scripts"),
             "--host", "127.0.0.1", "--port", str(self.port), "--log-level", "warning"],
            env=full, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        wait_http(self.url + "/stats", 60)

    def stats(self) -> dict:
        return httpx.get(self.url + "/stats", timeout=10).json()

    def reset(self) -> None:
        httpx.post(self.url + "/stats/reset", timeout=10)

    def control(self, **patch) -> dict:
        return httpx.post(self.url + "/control", json=patch, timeout=10).json()

    def stop(self) -> None:
        kill_tree(self.proc)


class Stack:
    """The application (N workers) + mock model endpoint, ready for requests."""

    def __init__(
        self, data_dir: Path, workers: int = 3, *, redis: bool = True, auth: bool = False,
        mock: Optional[Mock] = None, env: Optional[dict] = None, log_dir: Optional[Path] = None,
        collection: str = "coll_b41fdf7d552a",
    ) -> None:
        self.collection = collection
        self.workers = workers
        self.owns_mock = mock is None
        self.mock = mock or Mock()
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.prefix = f"mw{uuid.uuid4().hex[:8]}:"
        work = Path(data_dir)
        self.appdb = work / f"app_{uuid.uuid4().hex[:6]}.db"
        e = {
            **os.environ, "PYTHONIOENCODING": "utf-8", "TF_CPP_MIN_LOG_LEVEL": "3",
            "UPLOAD_DIR": str(work / "uploads"), "ASSETS_DIR": str(work / "assets"),
            "CHROMA_DB_DIR": str(work / "chroma_db"), "METADATA_DB_PATH": str(work / "metadata.db"),
            "TRACE_LOG_PATH": str(work / f"traces_{uuid.uuid4().hex[:4]}.jsonl"),
            "SUMMARY_CACHE_PATH": str(work / "summary_cache.db"),
            "SUMMARY_FAILURES_PATH": str(work / "summary_failures.jsonl"),
            "TELEMETRY_DB_URL": "sqlite:///" + self.appdb.as_posix(),
            "LLM_URL": self.mock.url + "/", "LLM_API_KEY": "mock-key", "LLM_MODEL": "mock-model",
            "EMBEDDING_URL": self.mock.url, "LLM_CONTEXT_TOKENS": "8192",
            "CACHE_ENABLED": "false", "RATE_LIMIT_ENABLED": "false", "ENTITY_EXTRACTION_ENABLED": "false",
            "APP_ENV": "development", "FOLLOWUP_SUGGESTIONS_ENABLED": "true",
            "AUTH_ENABLED": "true" if auth else "false", "JWT_SECRET": "mw-test-secret-0123456789abcdef-xyz" if auth else "",
            "REGISTRATION_ENABLED": "true", "HEALTH_PROBE_CACHE_SECONDS": "0",
            "REDIS_URL": REDIS_URL if redis else "", "REDIS_KEY_PREFIX": self.prefix,
            "VECTOR_WARMUP_ENABLED": "false", "INFERENCE_WARMUP_ENABLED": "false",
            "ANALYTICS_ADMIN_TOKEN": "", "AUDIT_ENABLED": "true",
        }
        e.update({k: str(v) for k, v in (env or {}).items()})
        self.env = e
        self.log = (log_dir or work) / f"server_{self.port}.log"
        logf = open(self.log, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.port),
             "--workers", str(workers), "--log-level", "warning"],
            cwd=str(BACKEND), env=e, stdout=logf, stderr=subprocess.STDOUT,
        )
        wait_http(self.base + "/api/health", 240)
        # all workers must be up before measuring: each new connection may land on a different one
        self.wait_workers(workers)

    def worker_pids(self) -> list[int]:
        import psutil

        try:
            kids = psutil.Process(self.proc.pid).children(recursive=True)
        except Exception:  # noqa: BLE001
            return []
        return [k.pid for k in kids if "multiprocessing" in " ".join(k.cmdline() or []) and "spawn_main" in " ".join(k.cmdline() or [])]

    def wait_workers(self, n: int, timeout: float = 120.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if len(self.worker_pids()) >= n:
                time.sleep(2.0)
                return
            time.sleep(0.5)

    def health(self) -> dict:
        return httpx.get(self.base + "/api/health", timeout=15).json()

    def stop(self) -> None:
        kill_tree(self.proc)
        if self.owns_mock:
            self.mock.stop()
        try:
            import redis

            r = redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.5)
            for k in r.scan_iter(match=self.prefix + "*"):
                r.delete(k)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------------------------- client
_CLIENTS: dict = {}
_CLIENTS_LOCK = threading.Lock()


def shared_http(base: str) -> httpx.Client:
    """One keep-alive client per server, like a browser. A NEW connection to the multi-worker test stack costs
    ~1.1 s on this Windows machine for every endpoint (measured: /api/health 1146 ms fresh vs 48 ms on a reused
    connection), which would swamp what the load test is trying to measure."""
    with _CLIENTS_LOCK:
        c = _CLIENTS.get(base)
        if c is None:
            c = httpx.Client(timeout=240, limits=httpx.Limits(max_connections=128, max_keepalive_connections=64, keepalive_expiry=120))
            _CLIENTS[base] = c
        return c


def stream_chat(base: str, query: str, collection: str, *, headers: Optional[dict] = None,
                timeout: float = 240.0, style: str = "brief", abort_after_s: Optional[float] = None,
                document_id: Optional[str] = None, abort_on_stage: Optional[str] = None, abort_delay_s: float = 0.5) -> dict:
    """One streamed chat as the web UI makes it. Returns timings (ms from send) and the done frame."""
    t0 = time.perf_counter()
    out: dict = {"ok": False, "query": query}
    body = {"query": query, "collection_id": collection, "answer_style": style}
    if document_id:
        body["document_id"] = document_id
    try:
        with shared_http(base).stream("POST", base + "/api/chat/stream", json=body, headers=headers or {}, timeout=timeout) as resp:
            out["status"] = resp.status_code
            if resp.status_code != 200:
                out["error"] = resp.read()[:200].decode("utf-8", "replace")
                return out
            event = None
            for line in resp.iter_lines():
                now = (time.perf_counter() - t0) * 1000
                if abort_after_s is not None and now / 1000.0 >= abort_after_s:
                    out["aborted_at_ms"] = round(now)
                    return out                      # leaving the `with` closes the connection mid-stream
                if abort_on_stage and out.get("_stage_seen_at") and now - out["_stage_seen_at"] >= abort_delay_s * 1000:
                    out["aborted_at_ms"] = round(now)
                    return out
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data = json.loads(line[5:])
                    if event == "stage" and abort_on_stage and data.get("stage") == abort_on_stage and data.get("status") == "running":
                        out["_stage_seen_at"] = now
                    if event == "meta":
                        out["trace_id"] = data.get("trace_id")
                    elif event == "delta":
                        out.setdefault("ttft_ms", now)
                    elif event == "done":
                        out["done_ms"] = now
                        out["done"] = data
                    elif event == "followups":
                        out["followups_ms"] = now
                    elif event == "error":
                        out["error"] = str(data)[:200]
            out["close_ms"] = (time.perf_counter() - t0) * 1000
            out["ok"] = "done" in out and "error" not in out
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        out["close_ms"] = (time.perf_counter() - t0) * 1000
    return out


def run_concurrent(n_requests: int, concurrency: int, fn) -> list:
    results: list = [None] * n_requests
    lock = threading.Lock()
    nxt = [0]

    def worker():
        while True:
            with lock:
                i = nxt[0]
                nxt[0] += 1
            if i >= n_requests:
                return
            results[i] = fn(i)

    ts = [threading.Thread(target=worker) for _ in range(concurrency)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return results


def pct(values, q):
    v = sorted(x for x in values if x is not None)
    return round(v[min(len(v) - 1, int(round(q * (len(v) - 1))))], 1) if v else None
