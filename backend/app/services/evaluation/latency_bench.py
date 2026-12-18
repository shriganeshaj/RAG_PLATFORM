"""
Stage-level latency measurement for the retrieval pipeline.

`retrieval_eval.py` answers "is the ranking good?"; this module answers "where
does the time go, and how bad is the tail?". They are deliberately separate:
IR metrics are deterministic given an index, latency is a distribution and has
to be reported as percentiles or it says nothing about production behaviour.

Design notes:
  - Percentiles use the nearest-rank method on the sorted sample. With the
    sample sizes a local benchmark can realistically produce (tens to low
    hundreds), interpolation invents precision that isn't there; nearest-rank
    always reports a value that was actually observed.
  - Every stage is timed independently and the stage list is data, not
    hardcoded, so a new pipeline stage shows up in the report by being timed
    rather than by editing the reporter.
  - Nothing here calls the LLM. Generation latency is measured separately (see
    scripts/run_latency_benchmark.py --generation) because one slow LLM call
    otherwise swamps every retrieval percentile in the same table.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Iterator, Optional

from pydantic import BaseModel, Field

# The canonical stage order for reports. A stage absent from a run is simply
# omitted from the table rather than reported as zero — "we never measured it"
# and "it took no time" must not look the same.
STAGE_ORDER = [
    "auth",
    "query_preprocess",
    "query_classify",
    "query_embedding",
    "metadata_filter",
    "document_routing",
    "vector_search",
    "bm25_search",
    "fusion",
    "rerank",
    "expansion",
    "dedup_diversity",
    "evidence",
    "packing",
    "retrieval_total",
    "ttft",
    "generation",
    "evaluation",
    "total",
]


class StagePercentiles(BaseModel):
    stage: str
    n: int
    mean_ms: float
    p50_ms: float
    p90_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float


class LatencyReport(BaseModel):
    label: str
    num_queries: int
    stages: list[StagePercentiles] = Field(default_factory=list)
    # Free-form counters averaged over the run (candidate counts, cache hits,
    # fallbacks). Kept alongside latency because a percentile without the
    # candidate count that produced it is not reproducible.
    counters: dict[str, float] = Field(default_factory=dict)
    errors: int = 0

    def stage(self, name: str) -> Optional[StagePercentiles]:
        for s in self.stages:
            if s.stage == name:
                return s
        return None


def percentile(sorted_values: list[float], q: float) -> float:
    """Nearest-rank percentile of an already-sorted, non-empty list.

    q is a fraction in [0, 1]. Nearest-rank returns an observed sample rather
    than an interpolated one — see the module docstring.
    """
    if not sorted_values:
        return 0.0
    rank = max(1, min(len(sorted_values), int(-(-q * len(sorted_values) // 1))))
    return sorted_values[rank - 1]


def summarize(stage: str, values: list[float]) -> StagePercentiles:
    ordered = sorted(values)
    n = len(ordered)
    return StagePercentiles(
        stage=stage,
        n=n,
        mean_ms=round(sum(ordered) / n, 2) if n else 0.0,
        p50_ms=round(percentile(ordered, 0.50), 2),
        p90_ms=round(percentile(ordered, 0.90), 2),
        p95_ms=round(percentile(ordered, 0.95), 2),
        p99_ms=round(percentile(ordered, 0.99), 2),
        max_ms=round(ordered[-1], 2) if n else 0.0,
    )


class LatencyCollector:
    """Accumulates per-stage samples across many queries.

    One collector per benchmark run. `measure()` is the only way to add a
    timing, so a stage can never be recorded with a hand-computed duration that
    silently excludes part of its work.
    """

    def __init__(self, label: str = "run"):
        self.label = label
        self._samples: dict[str, list[float]] = {}
        self._counters: dict[str, list[float]] = {}
        self.errors = 0
        self.num_queries = 0

    @contextmanager
    def measure(self, stage: str) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            self.record(stage, (time.perf_counter() - start) * 1000.0)

    def record(self, stage: str, ms: float) -> None:
        self._samples.setdefault(stage, []).append(ms)

    def count(self, name: str, value: float) -> None:
        self._counters.setdefault(name, []).append(float(value))

    def query_done(self) -> None:
        self.num_queries += 1

    def error(self) -> None:
        self.errors += 1

    def report(self) -> LatencyReport:
        known = [s for s in STAGE_ORDER if s in self._samples]
        extra = sorted(s for s in self._samples if s not in STAGE_ORDER)
        stages = [summarize(s, self._samples[s]) for s in known + extra]
        counters = {
            name: round(sum(values) / len(values), 3)
            for name, values in sorted(self._counters.items())
            if values
        }
        return LatencyReport(
            label=self.label,
            num_queries=self.num_queries,
            stages=stages,
            counters=counters,
            errors=self.errors,
        )


def format_latency_table(report: LatencyReport) -> str:
    """Fixed-width P50/P90/P95/P99 table — the §30 reporting format."""
    header = (
        f"{'stage':<20}{'n':>5}{'mean':>10}{'p50':>10}"
        f"{'p90':>10}{'p95':>10}{'p99':>10}{'max':>10}"
    )
    lines = [f"=== {report.label} ({report.num_queries} queries) ===", header, "-" * len(header)]
    for s in report.stages:
        lines.append(
            f"{s.stage:<20}{s.n:>5}{s.mean_ms:>10.1f}{s.p50_ms:>10.1f}"
            f"{s.p90_ms:>10.1f}{s.p95_ms:>10.1f}{s.p99_ms:>10.1f}{s.max_ms:>10.1f}"
        )
    if report.counters:
        lines.append("")
        lines.append("counters (mean per query):")
        for name, value in report.counters.items():
            lines.append(f"  {name:<34}{value:>12.3f}")
    if report.errors:
        lines.append(f"\nerrors: {report.errors}")
    return "\n".join(lines)


def format_comparison(before: LatencyReport, after: LatencyReport) -> str:
    """Side-by-side P95 delta table — the §D/§E before/after requirement."""
    stages = [s.stage for s in before.stages]
    stages += [s.stage for s in after.stages if s.stage not in stages]
    header = (
        f"{'stage':<20}{'before p95':>13}{'after p95':>13}"
        f"{'delta':>13}{'change':>10}"
    )
    lines = [
        f"=== {before.label} -> {after.label} ===",
        header,
        "-" * len(header),
    ]
    for name in stages:
        b, a = before.stage(name), after.stage(name)
        b_val = b.p95_ms if b else None
        a_val = a.p95_ms if a else None
        if b_val is None or a_val is None:
            lines.append(
                f"{name:<20}{(f'{b_val:.1f}' if b_val is not None else '-'):>13}"
                f"{(f'{a_val:.1f}' if a_val is not None else '-'):>13}{'-':>13}{'-':>10}"
            )
            continue
        delta = a_val - b_val
        pct = (delta / b_val * 100.0) if b_val else 0.0
        lines.append(
            f"{name:<20}{b_val:>13.1f}{a_val:>13.1f}{delta:>+13.1f}{pct:>+9.1f}%"
        )
    return "\n".join(lines)
