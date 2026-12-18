"""Diagnostics configuration: every threshold is an env-tunable setting (`DIAG_*`).

Why a separate settings class instead of more fields on `app.core.config.Settings`: the
platform settings object is shared by every subsystem (and edited by several people at once);
diagnostics thresholds are self-contained and are read only by this package.

About the defaults. Nothing here is an absolute latency budget. A production threshold that
nobody measured is a coin flip, so the latency and quality rules are RELATIVE: they compare the
current window to a baseline (a pinned baseline, else the equally long window before it) and
need all three of

    * a minimum number of samples on BOTH sides (tiny samples never alert),
    * a ratio against the baseline, and
    * a minimum absolute change (a 2 ms -> 4 ms stage is a 2x "regression" nobody can feel),

and for latency a rank-based significance test as well. The numbers below are conservative
starting values for those three knobs, not claims about this deployment; `GET
/api/admin/diagnostics/thresholds` shows what is in force and the calibration endpoint reports
the noise actually observed so they can be tuned from data.
"""
from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class DiagSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", env_prefix="DIAG_",
    )

    #: Master switch for stage-record persistence. Off = nothing is written, nothing breaks.
    enabled: bool = True

    # --- sample-size floors: below these a rule reports "insufficient data", never a finding -------
    min_samples: int = Field(default=30, ge=1)           # per side of a latency/rate comparison
    min_quality_samples: int = Field(default=20, ge=1)   # per side of a benchmark / quality comparison
    min_rate_events: int = Field(default=5, ge=1)        # events behind a rate (timeouts, fallbacks)

    # --- relative regression thresholds ----------------------------------------------------------
    latency_ratio: float = Field(default=1.5, gt=1.0)    # window p95 / baseline p95
    latency_min_delta_ms: float = Field(default=100.0, ge=0.0)
    significance_alpha: float = Field(default=0.01, gt=0.0, lt=1.0)  # Mann-Whitney, two-sided
    rate_increase_abs: float = Field(default=0.05, gt=0.0)  # +5 percentage points
    rate_increase_ratio: float = Field(default=2.0, gt=1.0)
    quality_drop_abs: float = Field(default=0.05, gt=0.0)   # absolute drop in a 0..1 metric
    cache_hit_rate_drop_abs: float = Field(default=0.15, gt=0.0)

    # --- analyzer heuristics ----------------------------------------------------------------------
    #: "High P95 with low execution time": queue+unaccounted share of the stage's p95 above this.
    queueing_share: float = Field(default=0.5, gt=0.0, lt=1.0)
    #: "Cache hits without latency gain": hit rate at least this, yet hit p50 is not this much
    #: lower than miss p50 (ratio hit/miss above `cache_no_gain_ratio`).
    cache_min_hit_rate: float = Field(default=0.3, gt=0.0, lt=1.0)
    cache_no_gain_ratio: float = Field(default=0.8, gt=0.0, lt=1.0)
    #: Evaluator failures above this share of evaluated traces are a finding.
    evaluator_failure_rate: float = Field(default=0.05, ge=0.0)

    # --- cold / warm / concurrency tagging ---------------------------------------------------------
    cold_requests: int = Field(default=3, ge=0)          # a worker's first N chat requests are "cold"
    concurrency_buckets: tuple[int, ...] = (1, 2, 4, 8)  # upper bounds of in-flight buckets

    # --- storage -----------------------------------------------------------------------------------
    retention_days: float = Field(default=30.0, ge=0.0)  # 0 = keep forever
    max_window_rows: int = Field(default=50_000, ge=100)  # most stage rows one read model scans

    # --- benchmark reports -------------------------------------------------------------------------
    #: "key=path,key=path". Empty = the quality-eval report dir used by the admin screen plus the
    #: collection benchmark's results dir, whichever exist.
    report_dirs: str = ""
    #: A document still `processing` after this long is reported as stuck (ingestion check).
    stuck_processing_minutes: float = Field(default=120.0, gt=0.0)

    # --- background alert evaluation (0 = disabled; alerts are still computed on demand) ----------
    alert_interval_seconds: float = Field(default=0.0, ge=0.0)
    alert_window_days: int = Field(default=1, ge=1, le=30)


@lru_cache(maxsize=1)
def get_diag_settings() -> DiagSettings:
    return DiagSettings()


def reset_diag_settings() -> None:
    """Tests change env vars between cases."""
    get_diag_settings.cache_clear()
