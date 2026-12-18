from types import SimpleNamespace

import pytest

from app.core.token_budget import OverBudgetError, TokenBudget, split_by_tokens
from app.core.tokens import count_tokens
from app.models.schemas import Chunk
from app.services.summarization.summarization_service import SummarizationService


def _msgs(user: str):
    return [{"role": "system", "content": "sys"}, {"role": "user", "content": user}]


def test_guard_passes_when_it_fits_and_records_max():
    b = TokenBudget(window=8192, safety_margin=800)
    n = b.guard(_msgs("hello world"), max_output=700)
    assert n > 0
    assert b.stats.snapshot()["max_prompt_tokens"] == n


def test_guard_raises_instead_of_truncating():
    b = TokenBudget(window=1000, safety_margin=100)
    with pytest.raises(OverBudgetError) as ei:
        b.guard(_msgs("word " * 2000), max_output=200)
    assert ei.value.window == 1000
    assert b.stats.snapshot()["rejected"] == 1


def test_input_budget_accounts_for_every_component():
    b = TokenBudget(window=8192, safety_margin=800)
    room = b.input_budget("system prompt", max_output=700, overhead="template")
    assert 8192 - 700 - 800 - 100 < room < 8192 - 700 - 800


def test_split_by_tokens_bounds_and_overlaps():
    text = " ".join(f"w{i}" for i in range(3000))
    pieces = split_by_tokens(text, max_tokens=500, overlap=50)
    assert len(pieces) > 1
    assert all(count_tokens(p) <= 500 for p in pieces)
    # overlap: the tail of one piece reappears at the head of the next
    assert pieces[0].split()[-5] in pieces[1]


def test_pack_never_returns_an_oversized_group():
    b = TokenBudget()
    items = ["alpha " * 50, "beta " * 900, "gamma " * 50]  # middle one alone exceeds 400
    groups = b.pack(items, max_tokens=400)
    for g in groups:
        assert sum(count_tokens(x) for x in g) <= 400


def _chunk(i: int, text: str) -> Chunk:
    return Chunk(chunk_id=f"c{i}", document_id="d", collection_id="col", text=text, page_number=i)


def test_summarizer_splits_batches_that_exceed_the_token_budget():
    # A huge char budget would put everything in one call; the token budget must
    # still force a split, and every prompt must pass the guard's size.
    settings = SimpleNamespace(
        llm_context_tokens=2048, llm_safety_margin_tokens=200,
        summarize_batch_chars=10_000_000, summarize_max_concurrency=1,
        summarize_map_max_tokens=200, summarize_reduce_max_tokens=200,
    )
    seen: list[int] = []

    def complete(system, user, max_tokens):
        seen.append(count_tokens(system) + count_tokens(user))
        return "summary"

    chunks = [_chunk(i, "lorem ipsum dolor sit amet " * 200) for i in range(1, 8)]
    SummarizationService(settings=settings, complete_fn=complete).summarize(chunks)
    assert len(seen) > 2
    assert max(seen) + 200 + 200 <= 2048  # prompt + output + margin fits the window


def test_reduce_regroups_summaries_that_overflow():
    settings = SimpleNamespace(
        llm_context_tokens=2048, llm_safety_margin_tokens=200,
        summarize_batch_chars=10_000_000, summarize_max_concurrency=1,
        summarize_map_max_tokens=200, summarize_reduce_max_tokens=200,
    )
    prompts: list[int] = []

    def complete(system, user, max_tokens):
        prompts.append(count_tokens(system) + count_tokens(user))
        return "short"

    svc = SummarizationService(settings=settings, complete_fn=complete)
    big = ["fact " * 600 for _ in range(6)]  # ~600 tokens each; 6 will not fit one call
    assert svc._reduce_tree(big) == "short"
    assert max(prompts) + 200 + 200 <= 2048
