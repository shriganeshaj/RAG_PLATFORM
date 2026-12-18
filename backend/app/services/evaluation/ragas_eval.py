"""
Optional RAGAS integration — cross-validate our in-house retrieval metrics
against the real RAGAS framework on the SAME retrievals.

RAGAS is an optional, heavy dependency (langchain + datasets). It is imported
lazily so the core app never requires it. Install with:

    pip install -r requirements/eval.txt

RAGAS is wired to THIS project's custom endpoints (Gemma chat + BGE-M3
embeddings) via thin LangChain adapters that reuse app.core.llm_client — so
RAGAS judges with the same models the pipeline uses, and we avoid RAGAS's
default OpenAI dependency and the non-standard endpoint path.

For a RETRIEVAL-quality comparison we use RAGAS's retrieval metrics
(context_precision + context_recall), which need only:
    question, retrieved contexts, ground_truth answer
— no generated answer required.
"""
from __future__ import annotations

from typing import Optional

from app.core.logger import get_logger

logger = get_logger(__name__)

RAGAS_METRICS = ["context_precision", "context_recall"]


def ragas_available() -> bool:
    """True if the optional ragas + datasets stack is importable."""
    try:
        import datasets  # noqa: F401
        import ragas  # noqa: F401

        return True
    except Exception:
        return False


def build_ragas_dataset_dict(
    questions: list[str], contexts: list[list[str]], ground_truths: list[str]
) -> dict:
    """Assemble the RAGAS/HF-Dataset column dict. Pure — testable without ragas.

    RAGAS expects: question (str), contexts (list[str]), ground_truth (str).
    """
    if not (len(questions) == len(contexts) == len(ground_truths)):
        raise ValueError("questions, contexts, and ground_truths must be equal length.")
    return {
        "question": list(questions),
        "contexts": [list(c) for c in contexts],
        "ground_truth": list(ground_truths),
    }


# ---------------------------------------------------------------------------
# LangChain adapters that reuse this project's custom endpoints
# ---------------------------------------------------------------------------

# RAGAS's faithfulness metric emits a JSON verdict PER claim in the answer, so a
# multi-claim answer (any real summary) needs a large output budget. At 800 tokens
# that JSON gets truncated -> unparseable -> the metric returns NaN on every real
# document. Keep this generous so the verdict list is never cut off.
_RAGAS_LLM_MAX_TOKENS = 4000


def _project_llm():
    """A LangChain LLM that calls the project's Gemma endpoint via chat_completion."""
    from langchain_core.language_models.llms import LLM

    from app.core.llm_client import chat_completion

    class _ProjectLLM(LLM):
        @property
        def _llm_type(self) -> str:
            return "project-gemma"

        def _call(self, prompt, stop=None, run_manager=None, **kwargs) -> str:
            return chat_completion(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=_RAGAS_LLM_MAX_TOKENS,
            )

    return _ProjectLLM()


def _project_embeddings():
    """LangChain Embeddings that call the project's BGE-M3 endpoint."""
    from langchain_core.embeddings import Embeddings

    from app.core.llm_client import embed_text, embed_texts

    class _ProjectEmbeddings(Embeddings):
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return embed_texts(texts)

        def embed_query(self, text: str) -> list[float]:
            return embed_text(text)

    return _ProjectEmbeddings()


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def run_ragas_retrieval(
    questions: list[str],
    contexts: list[list[str]],
    ground_truths: list[str],
    metric_names: Optional[list[str]] = None,
) -> dict[str, float]:
    """Run RAGAS retrieval metrics over the given retrievals and return the mean
    score per metric. Raises RuntimeError if ragas isn't installed."""
    if not ragas_available():
        raise RuntimeError(
            "RAGAS is not installed. Run: pip install -r requirements/eval.txt"
        )

    from datasets import Dataset
    from ragas import evaluate
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import context_precision, context_recall

    metric_names = metric_names or RAGAS_METRICS
    available = {"context_precision": context_precision, "context_recall": context_recall}
    metrics = [available[m] for m in metric_names if m in available]

    dataset = Dataset.from_dict(build_ragas_dataset_dict(questions, contexts, ground_truths))
    logger.info("Running RAGAS on %d items for metrics: %s", len(questions), metric_names)

    result = evaluate(
        dataset,
        metrics=metrics,
        llm=LangchainLLMWrapper(_project_llm()),
        embeddings=LangchainEmbeddingsWrapper(_project_embeddings()),
    )

    # Result supports dict-style access to the aggregate (mean) score per metric.
    out: dict[str, float] = {}
    for name in metric_names:
        try:
            out[name] = round(float(result[name]), 4)
        except Exception:  # noqa: BLE001 — surface as NaN rather than crash the run
            out[name] = float("nan")
    return out


def _is_finite(x) -> bool:
    """True if x is a real, non-NaN float."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return False
    return f == f  # False for NaN


def run_ragas_single(
    question: str,
    answer: str,
    contexts: list[str],
    ground_truth: Optional[str] = None,
    retries: int = 2,
) -> dict[str, float]:
    """Evaluate ONE (question, answer, contexts) with RAGAS, for live pipeline
    evaluation. Faithfulness + answer_relevancy need no reference; context
    precision/recall use ground_truth when available (else context_utilization,
    a reference-free precision, if the installed RAGAS provides it).

    Faithfulness is call-heavy (decompose answer into claims, then verify each),
    so a single transient endpoint drop ("Server disconnected...") makes RAGAS
    return NaN for it. Since those drops are transient, we retry the whole
    single-item evaluation up to `retries` times until the reference-free
    metrics come back as real numbers, then return the best result seen."""
    if not ragas_available():
        raise RuntimeError("RAGAS is not installed. Run: pip install -r requirements/eval.txt")

    from datasets import Dataset
    from ragas import evaluate
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import answer_relevancy, faithfulness

    metrics = [faithfulness, answer_relevancy]
    cols = {"question": [question], "answer": [answer], "contexts": [list(contexts)]}

    if ground_truth:
        from ragas.metrics import context_precision, context_recall
        metrics += [context_precision, context_recall]
        cols["ground_truth"] = [ground_truth]
    else:
        try:  # reference-free precision — not present in every RAGAS version
            from ragas.metrics import context_utilization
            metrics.append(context_utilization)
        except Exception:  # noqa: BLE001
            pass

    dataset = Dataset.from_dict(cols)
    reference_free = ("faithfulness", "answer_relevancy")

    best: dict[str, float] = {}
    for attempt in range(1, retries + 1):
        result = evaluate(
            dataset,
            metrics=metrics,
            llm=LangchainLLMWrapper(_project_llm()),
            embeddings=LangchainEmbeddingsWrapper(_project_embeddings()),
        )
        out: dict[str, float] = {}
        for name in ("faithfulness", "answer_relevancy", "context_precision",
                     "context_recall", "context_utilization"):
            try:
                out[name] = float(result[name])
            except Exception:  # noqa: BLE001 — metric not requested / not available
                pass

        # Keep whichever attempt resolved the most reference-free metrics.
        if sum(_is_finite(out.get(m)) for m in reference_free) > \
           sum(_is_finite(best.get(m)) for m in reference_free):
            best = out
        if all(_is_finite(out.get(m)) for m in reference_free):
            return out  # fully computed — done
        logger.warning(
            "RAGAS returned NaN for a reference-free metric (attempt %d/%d); "
            "likely a transient endpoint drop. Retrying.", attempt, retries,
        )

    return best


def _score(value, default: float = 0.0) -> float:
    """Clamp a RAGAS score to [0,1]; return `default` if missing/NaN.

    Default changed from 0.5 to 0.0 (Section 14 of the grounded-synthesis
    upgrade): a missing/NaN RAGAS value is a judge failure, not a neutral
    mid-confidence score, and 0.5 happened to sit exactly on
    mcp_faithfulness_min's default threshold — silently failing open. Callers
    that have a real fallback (e.g. context_precision via the in-house
    ranking judge) pass that explicitly instead of relying on this default.
    """
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    if f != f:  # NaN
        return default
    return max(0.0, min(1.0, f))


class RagasEvaluationService:
    """Live-pipeline evaluator backed by RAGAS. Returns the same EvaluationMetrics
    as the in-house evaluator, so the MCP gate / traces / dashboard are unchanged.

    RAGAS supplies the judged metrics (faithfulness, answer_relevancy, context
    precision/recall). Rank-based metrics (hit_rate, mrr, ndcg) are filled by the
    in-house ranking judge, since RAGAS does not compute them. Any RAGAS failure
    falls back entirely to the in-house evaluator so a chat request never breaks.
    """

    def __init__(self):
        from app.services.evaluation.evaluation_service import EvaluationService
        self._inhouse = EvaluationService()

    def evaluate(self, query, chunks, answer, ground_truth=None, evidence=None):
        from app.models.schemas import EvaluationMetrics
        from app.services.evaluation.evaluation_service import EvaluationJudgeError, _judge_text

        if not chunks:
            return EvaluationMetrics(
                context_precision=0.0, context_recall=0.0,
                faithfulness=0.0, answer_relevance=0.0,
                evaluation_status="failed", evaluation_error="no chunks retrieved",
            )

        # Same canonical-representation rule as the in-house evaluator: when
        # the caller already built an EvidenceItem set, RAGAS is fed THAT
        # text (via the same _judge_text()/to_evaluation_text() resolution),
        # not a second, independent read of chunk.text.
        context_items = evidence if evidence else chunks

        try:
            ranking = self._inhouse.evaluate_ranking(query, context_items)
        except EvaluationJudgeError:
            logger.warning(
                "In-house ranking judge failed inside the RAGAS evaluator; "
                "falling back to full in-house evaluation."
            )
            return self._inhouse.evaluate(query, chunks, answer, ground_truth, evidence=evidence)

        try:
            contexts = [_judge_text(c) for c in context_items]
            r = run_ragas_single(query, answer, contexts, ground_truth)
        except Exception:  # noqa: BLE001 — never break the chat pipeline on RAGAS
            logger.exception("RAGAS evaluation failed; falling back to in-house evaluator.")
            return self._inhouse.evaluate(query, chunks, answer, ground_truth, evidence=evidence)

        # A missing/NaN RAGAS metric is a judge failure (Section 14) — tracked
        # here so the MCP gate can fail closed on it, same as the in-house
        # evaluator. context_precision is excluded: it has a genuine
        # in-house fallback (the ranking judge), so falling back to that is
        # not itself a failure worth blocking on.
        failed_metrics = [
            name for name, value in (
                ("context_recall", r.get("context_recall")),
                ("faithfulness", r.get("faithfulness")),
                ("answer_relevancy", r.get("answer_relevancy")),
            )
            if not _is_finite(value)
        ]

        precision = r.get("context_precision", r.get("context_utilization"))
        return EvaluationMetrics(
            context_precision=_score(precision, ranking["context_precision"]),
            context_recall=_score(r.get("context_recall")),
            faithfulness=_score(r.get("faithfulness")),
            answer_relevance=_score(r.get("answer_relevancy")),
            hit_rate=ranking["hit_rate"],
            mrr=ranking["mrr"],
            ndcg=ranking["ndcg"],
            evaluation_status="failed" if failed_metrics else "ok",
            evaluation_error=(
                "; ".join(f"{m}: NaN/missing from RAGAS" for m in failed_metrics)
                if failed_metrics else None
            ),
        )
