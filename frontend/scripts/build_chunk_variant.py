"""Build a chunking VARIANT of the isolated benchmark index.

Clones the data copy, starts a real server on the clone with candidate chunk settings, deletes
the plain-text documents and uploads them again through the public API, so they are parsed,
chunked, embedded and indexed by exactly the production ingestion path. Every other document
(the PDFs, with their figures and tables) is left byte-identical, so a variant differs from the
baseline ONLY in how the text documents were chunked.

    python scripts/build_chunk_variant.py --src data/ai_bench --dst data/ai_bench_outline800 \
        --env CHUNK_STRATEGY=outline --env CHUNK_SIZE=800 --env CHUNK_OVERLAP=100

Nothing here touches the live data directory.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

import run_quality_eval as rq  # noqa: E402

DEFAULT_COLLECTION = "coll_b41fdf7d552a"
DEFAULT_DOC_MAP = BACKEND / "benchmarks" / "ai_collection" / "doc_map.json"
TEXT_SUFFIXES = (".txt", ".md")


def clone(src: Path, dst: Path) -> None:
    if dst.exists():
        raise SystemExit(f"{dst} already exists; refusing to overwrite a variant")
    dst.mkdir(parents=True)
    for name in ("metadata.db", "telemetry.db"):
        if (src / name).exists():
            shutil.copy2(src / name, dst / name)
    for name in ("chroma_db", "uploads", "assets"):
        if (src / name).exists():
            shutil.copytree(src / name, dst / name)
    c = sqlite3.connect(dst / "metadata.db")
    c.execute("DELETE FROM traces")
    c.commit()
    c.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, required=True)
    ap.add_argument("--dst", type=Path, required=True)
    ap.add_argument("--collection", default=DEFAULT_COLLECTION)
    ap.add_argument("--doc-map", type=Path, default=DEFAULT_DOC_MAP)
    ap.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--only", default="", help="comma-separated doc_map names to re-ingest (default: every text document)")
    ap.add_argument("--timeout", type=float, default=900.0)
    args = ap.parse_args()

    extra = dict(kv.split("=", 1) for kv in args.env)
    doc_map = json.loads(args.doc_map.read_text(encoding="utf-8"))
    only = {n.strip() for n in args.only.split(",") if n.strip()}
    text_docs = {n: f for n, f in doc_map.items()
                 if (n in only if only else Path(f).suffix.lower() in TEXT_SUFFIXES)}

    t0 = time.time()
    print(f"cloning {args.src} -> {args.dst} ...", flush=True)
    clone(args.src.resolve(), args.dst.resolve())
    print(f"  cloned in {time.time() - t0:.0f}s", flush=True)

    port = rq._free_port()
    base = f"http://127.0.0.1:{port}"
    env = rq.server_env(args.dst.resolve(), rq.PROFILES["default"], extra)
    proc = rq.start_server(env, port, args.dst / "build_server.log")
    try:
        rq.wait_healthy(base, proc)
        with httpx.Client(base_url=base, timeout=120) as client:
            docs = {d["filename"]: d for d in client.get("/api/documents", params={"collection_id": args.collection}).json()}
            for name, filename in text_docs.items():
                old = docs[filename]
                src_file = args.dst / "uploads" / f"{old['id']}{Path(filename).suffix}"
                data = src_file.read_bytes()
                r = client.delete(f"/api/documents/{old['id']}")
                r.raise_for_status()
                r = client.post("/api/upload", params={"collection_id": args.collection},
                                files={"file": (filename, data)}, timeout=120)
                r.raise_for_status()
                new = r.json()
                print(f"  {name}: {old['id']} ({old.get('chunk_count')} chunks) -> {new['id']}", flush=True)
            deadline = time.time() + args.timeout
            while time.time() < deadline:
                listed = {d["filename"]: d for d in client.get("/api/documents", params={"collection_id": args.collection}).json()}
                states = {fn: listed[fn]["status"] for fn in text_docs.values() if fn in listed}
                if all(s == "ready" for s in states.values()) and len(states) == len(text_docs):
                    break
                if any(s == "failed" for s in states.values()):
                    raise RuntimeError(f"ingestion failed: {states}")
                time.sleep(3)
            else:
                raise RuntimeError("ingestion did not finish in time")
            report = {fn: {"chunks": listed[fn]["chunk_count"], "id": listed[fn]["id"]} for fn in text_docs.values()}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except Exception:  # noqa: BLE001
            proc.kill()
    (args.dst / "variant.json").write_text(json.dumps({"parent": str(args.src), "env": extra, "reingested_documents": report,
                                                      "built_s": round(time.time() - t0)}, indent=1), encoding="utf-8")
    print(json.dumps(report, indent=1))
    print(f"done in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
