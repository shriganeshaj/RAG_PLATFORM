"""Verify the token budget against the REAL endpoint.

Builds N real map batches from a stored document, counts each prompt with the
platform tokenizer, then asks the endpoint for a 1-token completion and compares
our count with the server's own `usage.prompt_tokens`. Logs the max prompt size
and the worst under-count, which is what the safety margin has to cover.

    python scripts/verify_token_budget.py --collection coll_ecccf0d06249 --document doc_ba772ef1cae8 -n 20
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.prompts import SUMMARIZE_MAP_TEMPLATE, SUMMARIZE_SYSTEM_PROMPT  # noqa: E402
from app.core.tokens import count_message_tokens  # noqa: E402
from app.db.metadata_store import get_metadata_store  # noqa: E402
from app.services.summarization.summarization_service import (  # noqa: E402
    SummarizationService, _node_text,
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--collection", required=True)
    ap.add_argument("--document")
    ap.add_argument("-n", type=int, default=20)
    args = ap.parse_args()

    settings = get_settings()
    svc = SummarizationService(settings=settings)
    budget = svc._get_budget()
    chunks = get_metadata_store().list_all_chunks(
        collection_id=args.collection, document_id=args.document,
    )
    ordered = sorted(chunks, key=lambda c: (c.page_number, c.node_index))
    batches = svc._batch(ordered, settings.summarize_batch_chars)
    texts = svc._fit_texts(
        ["\n\n".join(_node_text(c) for c in b) for b in batches], svc._map_input_tokens(),
    )
    step = max(1, len(texts) // args.n)
    sample = texts[::step][: args.n]
    print(f"window={budget.window} margin={budget.safety_margin} "
          f"map_input_budget={svc._map_input_tokens()} batches={len(texts)} sampled={len(sample)}")

    url = settings.llm_url.rstrip("/") + "/"
    headers = {"Authorization": f"Bearer {settings.llm_api_key}"} if settings.llm_api_key else {}
    worst_under = 0
    max_ours = 0
    for i, text in enumerate(sample, 1):
        messages = [
            {"role": "system", "content": SUMMARIZE_SYSTEM_PROMPT},
            {"role": "user", "content": SUMMARIZE_MAP_TEMPLATE.format(text=text)},
        ]
        ours = count_message_tokens(messages)
        budget.guard(messages, settings.summarize_map_max_tokens, label="verify")
        r = httpx.post(url, headers=headers, timeout=120, verify=settings.llm_tls_verify, json={
            "model": settings.llm_model, "messages": messages, "max_tokens": 1,
        })
        r.raise_for_status()
        theirs = r.json()["usage"]["prompt_tokens"]
        max_ours = max(max_ours, ours)
        worst_under = max(worst_under, theirs - ours)
        print(f"{i:2d}: ours={ours:5d} server={theirs:5d} diff={theirs - ours:+d}")
    total_worst = max_ours + worst_under + settings.summarize_map_max_tokens + budget.safety_margin
    print(f"max prompt (ours)={max_ours}  worst under-count={worst_under}  "
          f"worst-case total incl. output+margin={total_worst} / window {budget.window}")


if __name__ == "__main__":
    main()
