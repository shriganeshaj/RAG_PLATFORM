"""The same cross-encoder as `cross_encoder.CrossEncoderScorer`, run by ONNX Runtime (int8 optional).

Same contract (`score_texts`, `__call__`, `warm_up`) so the reranker does not care which it has. The
ONNX file is exported once from the HF checkpoint and cached under `cache_dir`; a deployment can ship it
prebuilt. The export itself needs torch + transformers, serving needs only onnxruntime + the tokenizer.

Why: a 22M-parameter MiniLM cross-encoder in ONNX int8 scores a candidate pool in tens of milliseconds
on CPU, against seconds for the 568M multilingual model and 12-18 s for an LLM listwise call on this
deployment's endpoint. Quality against the LLM reranker is MEASURED (scripts/run_rerank_benchmark.py),
not assumed: smaller cross-encoders are English-centric and score on a different scale.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Optional

from app.core.logger import get_logger
from app.models.schemas import RetrievedChunk
from app.services.reranking.cross_encoder import _check_budget, _gated

logger = get_logger(__name__)


class OnnxCrossEncoderScorer:
    def __init__(
        self, model_name: str, max_length: int = 256, batch_size: int = 16, threads: int = 0,
        quantize: bool = True, cache_dir: str = "", concurrency: int = 2,
    ):
        self.model_name = model_name
        self.max_length = int(max_length)
        self.batch_size = max(1, int(batch_size))
        self.threads = int(threads)
        self.quantize = bool(quantize)
        self.cache_dir = Path(cache_dir or "data/models/onnx")
        self.concurrency = int(concurrency)
        self._lock = threading.Lock()
        self._session = None
        self._tokenizer = None
        self._input_names: list[str] = []
        self.load_seconds: Optional[float] = None
        self.onnx_path: Optional[Path] = None

    # -- model preparation ---------------------------------------------------------------
    def _paths(self) -> tuple[Path, Path]:
        safe = self.model_name.replace("/", "__")
        fp32 = self.cache_dir / f"{safe}.onnx"
        return fp32, (self.cache_dir / f"{safe}.int8.onnx") if self.quantize else fp32

    def _export(self, fp32: Path, target: Path) -> None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        fp32.parent.mkdir(parents=True, exist_ok=True)
        if not fp32.exists():
            tok = AutoTokenizer.from_pretrained(self.model_name)
            model = AutoModelForSequenceClassification.from_pretrained(self.model_name)
            model.train(False)                      # inference mode (same as .eval())
            enc = tok("query", "passage", return_tensors="pt")
            names = [k for k in ("input_ids", "attention_mask", "token_type_ids") if k in enc]
            axes = {k: {0: "batch", 1: "seq"} for k in names}
            axes["logits"] = {0: "batch"}
            with torch.inference_mode():
                torch.onnx.export(
                    model, tuple(enc[k] for k in names), str(fp32), input_names=names,
                    output_names=["logits"], dynamic_axes=axes, opset_version=14,
                )
        if self.quantize and not target.exists():
            from onnxruntime.quantization import QuantType, quantize_dynamic

            quantize_dynamic(str(fp32), str(target), weight_type=QuantType.QInt8)

    def _ensure_loaded(self) -> None:
        if self._session is not None:
            return
        with self._lock:
            if self._session is not None:
                return
            started = time.perf_counter()
            import onnxruntime as ort
            from transformers import AutoTokenizer

            fp32, path = self._paths()
            if not path.exists():
                logger.info("Exporting %s to ONNX (%s)...", self.model_name, path)
                self._export(fp32, path)
            options = ort.SessionOptions()
            if self.threads > 0:
                options.intra_op_num_threads = self.threads
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
            self._tokenizer = AutoTokenizer.from_pretrained(self.model_name)
            self._input_names = [i.name for i in session.get_inputs()]
            self._session, self.onnx_path = session, path
            self.load_seconds = time.perf_counter() - started
            logger.info("ONNX cross-encoder %s loaded from %s in %.1fs.", self.model_name, path, self.load_seconds)

    def warm_up(self) -> None:
        self._ensure_loaded()
        self.score_texts("warm up", ["warm up"])

    # -- scoring ------------------------------------------------------------------------------
    def score_texts(self, query: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        import numpy as np

        self._ensure_loaded()
        with _gated(self.concurrency):
            # Shortest-first batching keeps padding (wasted compute) small; scores return in input order.
            order = sorted(range(len(passages)), key=lambda i: len(passages[i]))
            out = [0.0] * len(passages)
            for start in range(0, len(order), self.batch_size):
                _check_budget("onnx cross-encoder")
                idx = order[start:start + self.batch_size]
                enc = self._tokenizer(
                    [query] * len(idx), [passages[i] for i in idx], padding=True, truncation="only_second",
                    max_length=self.max_length, return_tensors="np",
                )
                feed = {k: enc[k].astype("int64") for k in self._input_names if k in enc}
                logits = self._session.run(["logits"], feed)[0]
                logits = logits.reshape(len(idx), -1)[:, -1]
                probs = 1.0 / (1.0 + np.exp(-logits.astype("float64")))
                for i, p in zip(idx, probs):
                    out[i] = float(p)
        return out

    def __call__(self, query: str, chunks: list[RetrievedChunk]) -> list[float]:
        from app.services.reranking.reranker_service import _describe_candidate

        return self.score_texts(query, [_describe_candidate(c) for c in chunks])
