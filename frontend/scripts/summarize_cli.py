"""Summarize large documents from the command line, and manage failures.

    python scripts/summarize_cli.py summarize --collection COLL [--document DOC] [--out book.md]
    python scripts/summarize_cli.py failures [--document DOC]
    python scripts/summarize_cli.py retry-failed [--document DOC]

Resuming needs no flag: every finished LLM call is stored (data/summary_cache.db)
the moment it returns, so after a kill or a crash, running `summarize` again skips
finished work and only calls the model for what is missing. Changing one section of
the PDF re-does only the batches whose text changed.
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.db.metadata_store import get_metadata_store  # noqa: E402
from app.services.progress import get_progress_tracker  # noqa: E402
from app.services.summarization.summarization_service import SummarizationService  # noqa: E402
from app.services.summarization.summary_cache import get_summary_cache  # noqa: E402


def _watch(job_id: str, stop: threading.Event) -> None:
    last = ""
    while not stop.wait(3):
        p = get_progress_tracker().get(job_id)
        if not p:
            continue
        line = f"[{p.get('stage')}] {p.get('current', 0)}/{p.get('total', 0)} {p.get('detail', '')}"
        if line != last:
            print(line, flush=True)
            last = line


def cmd_summarize(args) -> int:
    settings = get_settings()
    chunks = get_metadata_store().list_all_chunks(
        collection_id=args.collection, document_id=args.document,
    )
    if not chunks:
        print("No indexed chunks for that collection/document.", file=sys.stderr)
        return 1
    cache = get_summary_cache(settings.summary_cache_path)
    job_id = f"cli_{int(time.time())}"
    get_progress_tracker().start(job_id, "summarize", args.document or args.collection)
    stop = threading.Event()
    threading.Thread(target=_watch, args=(job_id, stop), daemon=True).start()
    t0 = time.time()
    tracker = get_progress_tracker()
    try:
        summary = SummarizationService(settings=settings).summarize_hierarchical(chunks, job_id=job_id)
    except BaseException as exc:
        tracker.finish(job_id, status="failed", error=str(exc))
        raise
    finally:
        stop.set()
    tracker.finish(job_id, status="done")
    elapsed = time.time() - t0
    print(f"\ncache hits={cache.hits} misses={cache.misses} elapsed={elapsed:.0f}s")
    if args.out:
        Path(args.out).write_text(summary, encoding="utf-8")
        print(f"Wrote {args.out}")
    else:
        print("\n" + summary)
    pending = cache.list_failures(args.document)
    if pending:
        print(f"\n{len(pending)} item(s) failed. Run: retry-failed, then summarize again.", file=sys.stderr)
        return 2
    return 0


def cmd_failures(args) -> int:
    rows = get_summary_cache(get_settings().summary_cache_path).list_failures(args.document)
    for r in rows:
        print(f"#{r['id']} doc={r['doc_id']} level={r['level']} attempts={r['attempts']} "
              f"tokens_out={r['max_tokens']} error={r['error'][:120]}")
    print(f"{len(rows)} unresolved failure(s).")
    return 0


def cmd_retry(args) -> int:
    result = SummarizationService(settings=get_settings()).retry_failed(args.document)
    print(result)
    return 0 if not result["still_failing"] else 2


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("summarize")
    s.add_argument("--collection", required=True)
    s.add_argument("--document")
    s.add_argument("--out")
    s.set_defaults(fn=cmd_summarize)
    for name, fn in (("failures", cmd_failures), ("retry-failed", cmd_retry)):
        p = sub.add_parser(name)
        p.add_argument("--document")
        p.set_defaults(fn=fn)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
