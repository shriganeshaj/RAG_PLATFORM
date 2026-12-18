"""Request-path overhead benchmark: latency and throughput of the cheap endpoints.

Measures what the middleware stack and the auth layer cost per request, WITHOUT any model
call, so two versions of the app can be compared like for like (the RAG evaluation measures
the expensive path end to end). Starts a throwaway server per run.

    python scripts/bench_api_overhead.py --label final
    python scripts/bench_api_overhead.py --label baseline --app-root path/to/frozen/backend
    python scripts/bench_api_overhead.py --compare baseline.json final.json
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
PW = "Tr1cky-Horse-Battery-9x"
ROOT_PW = "Another-Solid-Pass-77!"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pct(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def run(app_root: Path, n: int, workers: int, redis_url: str) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="bench_"))
    d = str(tmp).replace("\\", "/")
    env = {
        **os.environ,
        "TELEMETRY_DB_URL": f"sqlite:///{d}/app.db", "METADATA_DB_PATH": f"{d}/meta.db",
        "CHROMA_DB_DIR": f"{d}/chroma", "CHROMA_PERSIST_DIR": f"{d}/chroma", "UPLOAD_DIR": f"{d}/uploads",
        "ASSETS_DIR": f"{d}/assets", "TRACE_LOG_PATH": f"{d}/t.jsonl", "SUMMARY_CACHE_PATH": f"{d}/s.db",
        "JWT_SECRET": "bench-" + "x7Qp2LmN9vB4kR8sT1wZ" * 2, "AUTH_ENABLED": "true", "REGISTRATION_ENABLED": "false",
        "APP_ENV": "development", "ANALYTICS_ADMIN_TOKEN": "", "PROVISION_ADMIN_PASSWORD": ROOT_PW,
        "RATE_LIMIT_ENABLED": "true", "RATE_LIMIT_PER_MINUTE": "1000000", "REDIS_URL": redis_url,
        "REDIS_KEY_PREFIX": f"bench{os.getpid()}:", "ENTITY_EXTRACTION_ENABLED": "false",
    }
    subprocess.run([sys.executable, "scripts/provision_admin.py", "--email", "root@bench.test"], cwd=app_root, env=env,
                   capture_output=True, text=True, check=True)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    launcher = os.environ.get("BENCH_LAUNCHER")
    cmd = [sys.executable, launcher, str(port)] if launcher else [
        sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"]
    proc = subprocess.Popen(cmd, cwd=app_root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        for _ in range(120):
            try:
                if httpx.get(f"{base}/healthz", timeout=2).status_code == 200:
                    break
            except Exception:  # noqa: BLE001
                time.sleep(1)
        tok = httpx.post(f"{base}/api/auth/login", json={"email": "root@bench.test", "password": ROOT_PW},
                         headers={"X-Token-Delivery": "body"}, timeout=30).json()["access_token"]
        auth = {"Authorization": f"Bearer {tok}"}
        client = httpx.Client(base_url=base, headers=auth, timeout=30, limits=httpx.Limits(max_connections=workers * 2))
        client.post("/api/collections", json={"name": "bench"})
        endpoints = {
            "GET /healthz": ("GET", "/healthz", None),
            "GET /api/auth/me": ("GET", "/api/auth/me", None),
            "GET /api/collections": ("GET", "/api/collections", None),
            "POST /api/auth/login": ("POST", "/api/auth/login", {"email": "root@bench.test", "password": ROOT_PW}),
        }
        out = {}
        for name, (method, path, body) in endpoints.items():
            n_here = max(10, n // 10) if "login" in name else n   # bcrypt is slow by design
            for _ in range(10):  # warm-up
                client.request(method, path, json=body)

            def one(_):
                t = time.perf_counter()
                r = client.request(method, path, json=body)
                return (time.perf_counter() - t) * 1000, r.status_code

            t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(one, range(n_here)))
            wall = time.perf_counter() - t0
            lat = [r[0] for r in results]
            out[name] = {
                "n": n_here, "errors": sum(1 for r in results if r[1] >= 500),
                "p50_ms": round(statistics.median(lat), 2), "p95_ms": round(pct(lat, 95), 2),
                "p99_ms": round(pct(lat, 99), 2), "rps": round(n_here / wall, 1),
            }
            print(f"{name:24} n={n_here:5} p50={out[name]['p50_ms']:8.2f}ms p95={out[name]['p95_ms']:8.2f}ms "
                  f"rps={out[name]['rps']:8.1f} 5xx={out[name]['errors']}", flush=True)
        return out
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()


def compare(a_path: Path, b_path: Path) -> None:
    a, b = json.loads(a_path.read_text()), json.loads(b_path.read_text())
    print(f"{'endpoint':24} {'p50 ms':>16} {'p95 ms':>16} {'rps':>16}")
    for name in a["results"]:
        x, y = a["results"][name], b["results"].get(name)
        if not y:
            continue
        print(f"{name:24} {x['p50_ms']:7.2f} -> {y['p50_ms']:6.2f} {x['p95_ms']:7.2f} -> {y['p95_ms']:6.2f} "
              f"{x['rps']:7.1f} -> {y['rps']:6.1f}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="run")
    ap.add_argument("--app-root", type=Path, default=BACKEND)
    ap.add_argument("-n", type=int, default=600)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--redis-url", default="")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--compare", nargs=2, type=Path, default=None)
    args = ap.parse_args()
    if args.compare:
        compare(*args.compare)
        return 0
    results = run(args.app_root, args.n, args.workers, args.redis_url)
    if args.out:
        args.out.write_text(json.dumps({"label": args.label, "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
