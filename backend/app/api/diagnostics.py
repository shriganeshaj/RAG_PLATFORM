"""Diagnostics API: `/api/admin/diagnostics/*`.

Authorization (all server-side; the UI only mirrors it):

  * Every route needs an admin (`require_admin`): `admin` (own tenant) or `super_admin` / the machine
    token (platform). Anonymous callers get 401 whenever authentication is configured.
  * Tenant callers are confined IN THE QUERY (tenant id + the knowledge bases they may read, via
    `Scope`). A trace outside the scope is a 404, indistinguishable from a trace that does not exist.
  * Platform-only (`require_platform_admin`): process-level caches / Redis / governor, benchmark
    reports (they ran on the benchmark corpus, not on any tenant's data), and pinning the PLATFORM
    baseline. A tenant admin may pin their own tenant's baseline.
  * Nothing returned contains prompts, answers or passages: stage records hold counts, durations and
    short codes; trace spans are passed through the numbers-only filter the traces API already uses.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import audit
from app.api.deps import get_metadata_store_dep, get_observability_service_dep, get_vector_store_dep
from app.api.scoping import readable_collection_ids
from app.api.traces import _numbers_only
from app.auth.authorization import Identity
from app.auth.deps import authorize_collection, get_db, require_admin, require_platform_admin, tenant_scope
from app.auth.models import User
from app.auth.rbac import Permission, Role
from app.core.config import get_settings
from app.core.logger import get_logger
from app.db.metadata_store import MetadataStore
from app.diagnostics import caches as diag_caches
from app.diagnostics import index_health, queries, quality, regression, reports, service
from app.diagnostics.config import get_diag_settings
from app.diagnostics.queries import Scope
from app.diagnostics.stages import REQUIRED_STAGES, STAGE_LABEL, STAGES
from app.services.observability.observability_service import ObservabilityService

router = APIRouter(prefix="/api/admin/diagnostics", tags=["diagnostics"])
logger = get_logger(__name__)

MAX_HOURS = 24 * 90


def _identity(user: Optional[User]) -> Identity:
    if user is not None:
        return Identity.from_user(user)
    return Identity(user_id=None, tenant_id=get_settings().default_tenant_id, role=Role.SUPER_ADMIN, is_admin=True)


def _scope(identity: Identity, store: MetadataStore, collection_id: Optional[str]) -> Scope:
    """The confinement for this request. An explicit collection must be one the caller may read."""
    if collection_id:
        authorize_collection(identity, collection_id, Permission.DOCUMENT_READ, store=store)
    ids = readable_collection_ids(store, identity)
    return Scope(
        tenant_id=tenant_scope(identity),
        collection_ids=None if ids is None else tuple(ids),
        collection_id=collection_id or None,
    )


def _hours(hours: int) -> int:
    return max(1, min(int(hours), MAX_HOURS))


def _window(hours: int):
    return service.window(_hours(hours))


def _platform_only(reason: str) -> dict[str, Any]:
    return {"available": False, "reason": reason}


@router.get("/capabilities")
def capabilities(user: Optional[User] = Depends(require_admin)) -> dict[str, Any]:
    identity = _identity(user)
    platform = tenant_scope(identity) is None
    real = user is not None
    return {
        "scope": "platform" if platform else "tenant", "tenant_id": identity.tenant_id,
        "can": {
            "view_diagnostics": True,
            "view_process_internals": platform,      # caches, Redis, governor
            "view_benchmarks": platform,
            "pin_baseline": real,
            "pin_platform_baseline": platform and real,
        },
    }


# ─── pipeline health + stage latency ────────────────────────────────────────────────────

@router.get("/health")
def pipeline_health(
    hours: int = Query(default=168, ge=1, le=MAX_HOURS), collection_id: Optional[str] = None,
    db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    scope = _scope(_identity(user), store, collection_id)
    since, until = _window(hours)
    rows = queries.stage_rows(db, scope, since, until)
    traces = queries.trace_rows(db, scope, since, until)
    stats = queries.stage_statistics(rows)
    out = queries.pipeline_health(traces, stats, _hours(hours))
    out.update({"scope": scope.label, "collection_id": collection_id, "window_hours": _hours(hours),
                "since": since.isoformat(), "until": until.isoformat(),
                "truncated": len(rows) >= get_diag_settings().max_window_rows})
    if not traces:
        out["available"] = False
        out["reason"] = "No traced requests were recorded in this window."
    else:
        out["available"] = True
    return out


@router.get("/stages")
def stage_latency(
    hours: int = Query(default=168, ge=1, le=MAX_HOURS), collection_id: Optional[str] = None,
    stage: Optional[str] = Query(default=None, max_length=48),
    db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    scope = _scope(_identity(user), store, collection_id)
    since, until = _window(hours)
    rows = queries.stage_rows(db, scope, since, until)
    out: dict[str, Any] = {"scope": scope.label, "window_hours": _hours(hours), "stages": queries.stage_statistics(rows),
                           "order": [k for k, _, _ in STAGES], "required": list(REQUIRED_STAGES),
                           "truncated": len(rows) >= get_diag_settings().max_window_rows,
                           "notes": ["Sub-stages of retrieval (embedding, dense, sparse, exact, fusion) have measured durations; "
                                     "their start/end are placed inside the retrieval span and flagged approximate.",
                                     "queue_ms/execution_ms/retry_ms exist only for stages that make model calls."]}
    if stage:
        if stage not in {k for k, _, _ in STAGES}:
            raise HTTPException(status_code=404, detail="Unknown stage")
        out["split"] = queries.stage_split(rows, stage)
    return out


# ─── findings, alerts, baseline ────────────────────────────────────────────────────────────

@router.get("/findings")
def findings(
    hours: int = Query(default=24, ge=1, le=MAX_HOURS), collection_id: Optional[str] = None,
    baseline: str = Query(default="auto", pattern="^(auto|pinned|prior|none)$"),
    db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    scope = _scope(_identity(user), store, collection_id)
    since, until = _window(hours)
    return service.public(service.analyze(db, scope, since, until, baseline=baseline))


@router.get("/alerts")
def list_alerts(
    include_resolved: bool = False, limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db), user: Optional[User] = Depends(require_admin),
    store: MetadataStore = Depends(get_metadata_store_dep),
) -> dict[str, Any]:
    scope = _scope(_identity(user), store, None)
    return {"scope": scope.label, "alerts": regression.list_alerts(db, scope.label, include_resolved=include_resolved, limit=limit)}


@router.post("/alerts/evaluate")
def evaluate_alerts(
    hours: int = Query(default=24, ge=1, le=MAX_HOURS), db: Session = Depends(get_db),
    store: MetadataStore = Depends(get_metadata_store_dep), user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    """Run the regression rules now and record the result (alerts persist and de-duplicate on rule+stage)."""
    scope = _scope(_identity(user), store, None)
    return {"scope": scope.label, **service.evaluate_and_alert(db, scope, _hours(hours))}


class BaselineRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    hours: int = Field(default=168, ge=1, le=MAX_HOURS)


@router.get("/baseline")
def get_baseline(
    db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    scope = _scope(_identity(user), store, None)
    found = service.active_baseline(db, scope)
    if found is None:
        return {"scope": scope.label, "pinned": False, "mode": "prior_window",
                "note": "No baseline pinned: each window is compared with the equally long window before it."}
    row, payload = found
    return {"scope": scope.label, "pinned": True, "name": row.name, "id": row.id, "created_by": row.created_by,
            "created_at": row.created_at.isoformat(), "samples": payload.get("pinned_samples"),
            "window": [row.window_start.isoformat() if row.window_start else None, row.window_end.isoformat() if row.window_end else None]}


@router.post("/baseline", status_code=201)
def pin_baseline(
    body: BaselineRequest, db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    """Freeze a window as the reference. Needs a real account (the machine token cannot change what 'normal'
    means), and a tenant admin can only pin their own tenant's baseline."""
    if user is None:
        raise HTTPException(status_code=403, detail="Pinning a baseline needs a signed-in administrator account.")
    identity = _identity(user)
    scope = _scope(identity, store, None)
    since, until = _window(body.hours)
    result = service.pin_baseline(db, scope, since, until, body.name, created_by=str(user.user_id))
    audit.record("diagnostics.baseline_pinned", actor=user, request=None, tenant_id=identity.tenant_id,
                 target_type="diagnostics_baseline", target_id=str(result["id"]),
                 detail={"scope": scope.label, "name": body.name, "hours": body.hours})
    return result


# ─── traces: list + drill-down ──────────────────────────────────────────────────────────────

@router.get("/traces")
def trace_list(
    hours: int = Query(default=168, ge=1, le=MAX_HOURS), collection_id: Optional[str] = None,
    status: Optional[str] = Query(default=None, pattern="^(success|degraded|failed|cancelled)$"),
    outcome: Optional[str] = Query(default=None, max_length=24),
    stage: Optional[str] = Query(default=None, max_length=48),
    limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    scope = _scope(_identity(user), store, collection_id)
    since, until = _window(hours)
    return queries.list_traces(db, scope, since, until, status=status, stage=stage, outcome=outcome, limit=limit, offset=offset)


@router.get("/traces/{trace_id}")
def trace_drilldown(
    trace_id: str, db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    observability: ObservabilityService = Depends(get_observability_service_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    scope = _scope(_identity(user), store, None)
    detail = queries.trace_detail(db, scope, trace_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Trace not found")
    # Execution evidence: the trace's spans reduced to numbers and strategy labels (no prompt, passages or answer).
    spans: dict[str, Any] = {}
    try:
        trace = observability.get_trace(trace_id)
        if trace is not None:
            spans = {name: {"start_ts": s.start_ts, "end_ts": s.end_ts, "latency_ms": s.latency_ms,
                            "data": _numbers_only(s).data} for name, s in trace.spans.items()}
    except Exception:  # noqa: BLE001
        logger.debug("span evidence unavailable for %s", trace_id, exc_info=True)
    detail["spans"] = spans
    detail["langfuse_url"] = observability.langfuse_trace_url(trace_id)
    detail["trace_page"] = f"/traces/{trace_id}"
    # Stage-level hypotheses for the failing stage(s) of THIS trace.
    from app.diagnostics.findings import hypotheses_for

    detail["hypotheses"] = [
        {"stage": s["stage"], "status": s["status"], "fallback_reason": s["fallback_reason"],
         "likely_causes": hypotheses_for(s["stage"])[0], "investigate": hypotheses_for(s["stage"])[1], "label": "hypothesis"}
        for s in detail["stages"] if s["status"] in ("failed", "degraded") and not s["parent"]
    ] + [
        {"stage": s["stage"], "status": s["status"], "fallback_reason": s["fallback_reason"],
         "likely_causes": hypotheses_for(s["stage"])[0], "investigate": hypotheses_for(s["stage"])[1], "label": "hypothesis"}
        for s in detail["stages"] if s["status"] in ("failed", "degraded") and s["parent"]
    ]
    return detail


# ─── model-call ledger ───────────────────────────────────────────────────────────────────────

@router.get("/model-calls")
def model_calls(
    hours: int = Query(default=168, ge=1, le=MAX_HOURS), collection_id: Optional[str] = None,
    db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    identity = _identity(user)
    scope = _scope(identity, store, collection_id)
    since, until = _window(hours)
    out = queries.model_call_stats(db, scope, since, until)
    out.update({"scope": scope.label, "window_hours": _hours(hours), "source": "diag_model_calls (persisted ledger, all workers)"})
    if tenant_scope(identity) is None:
        try:
            from app.core.llm_governor import get_governor
            from app.core.llm_ledger import get_ledger

            out["live"] = {"worker_ledger": get_ledger().snapshot(), "governor": get_governor().snapshot(),
                           "note": "This worker's in-memory ledger and governor only."}
        except Exception:  # noqa: BLE001
            out["live"] = _platform_only("Live ledger/governor unavailable.")
    else:
        out["live"] = _platform_only("Process-level ledger and governor state are visible to platform administrators only.")
    return out


# ─── caches / redis ────────────────────────────────────────────────────────────────────────────

@router.get("/caches")
def caches(
    hours: int = Query(default=168, ge=1, le=MAX_HOURS), collection_id: Optional[str] = None,
    db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    identity = _identity(user)
    scope = _scope(identity, store, collection_id)
    since, until = _window(hours)
    rows = queries.stage_rows(db, scope, since, until)
    out: dict[str, Any] = {"scope": scope.label, "avoided_work": diag_caches.avoided_work(rows)}
    if tenant_scope(identity) is None:
        out["process"] = diag_caches.process_snapshot()
    else:
        out["process"] = _platform_only("Cache and Redis counters are process-level and visible to platform administrators only.")
    return out


# ─── quality: live signals + ingestion/index health ────────────────────────────────────────────────

@router.get("/quality")
def quality_view(
    hours: int = Query(default=168, ge=1, le=MAX_HOURS), collection_id: Optional[str] = None,
    db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    vector_store=Depends(get_vector_store_dep), user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    identity = _identity(user)
    scope = _scope(identity, store, collection_id)
    since, until = _window(hours)
    rows = queries.stage_rows(db, scope, since, until)
    traces = queries.trace_rows(db, scope, since, until)
    ids: Optional[list[str]]
    if collection_id:
        ids = [collection_id]
    else:
        ids = None if scope.collection_ids is None else list(scope.collection_ids)
    return {
        "scope": scope.label,
        "live": quality.live_quality_signals(rows, traces),
        "index_health": index_health.run_checks(store, ids, vector_store if ids is None else None),
    }


# ─── benchmarks (platform) ────────────────────────────────────────────────────────────────────────

_BENCH_REASON = "Benchmark reports ran on the benchmark corpus, not on any tenant's data; they are visible to platform administrators only."


@router.get("/benchmarks")
def benchmark_list(_admin=Depends(require_platform_admin)) -> dict[str, Any]:
    items = reports.list_reports()
    if not items:
        return {"available": False, "reason": "No benchmark reports were found.", "reports": []}
    return {"available": True, "reports": items}


@router.get("/benchmarks/diagnose")
def benchmark_diagnose(name: str = Query(max_length=120), _admin=Depends(require_platform_admin)) -> dict[str, Any]:
    report = reports.load_report(name)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return quality.diagnose_report(report)


@router.get("/benchmarks/compare")
def benchmark_compare(
    current: str = Query(max_length=120), baseline: str = Query(max_length=120),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    cur, base = reports.load_report(current), reports.load_report(baseline)
    if cur is None or base is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return quality.compare_reports(cur, base)


@router.get("/benchmarks/strategies")
def benchmark_strategies(
    k: str = Query(default="5", pattern="^(1|3|5|10|20)$"), _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    report = reports.load_strategy_report()
    if report is None:
        return {"available": False, "reason": "No dense/sparse/hybrid retrieval report was found (run scripts/run_collection_retrieval.py)."}
    return {"available": True, **quality.analyze_strategies(report, None, k)}


# ─── configuration + instrumentation coverage ────────────────────────────────────────────────────────

@router.get("/thresholds")
def thresholds(_user: Optional[User] = Depends(require_admin)) -> dict[str, Any]:
    cfg = get_diag_settings()
    return {"effective": cfg.model_dump(), "env_prefix": "DIAG_",
            "note": "Defaults are conservative starting points for RELATIVE comparisons (ratio vs baseline, minimum samples, "
                    "significance), not absolute latency budgets. Tune them from the noise observed in your own baseline."}


@router.get("/coverage")
def coverage(
    hours: int = Query(default=168, ge=1, le=MAX_HOURS), collection_id: Optional[str] = None,
    db: Session = Depends(get_db), store: MetadataStore = Depends(get_metadata_store_dep),
    user: Optional[User] = Depends(require_admin),
) -> dict[str, Any]:
    """Which of the fifteen stages actually appear in recorded requests, and how each was measured."""
    scope = _scope(_identity(user), store, collection_id)
    since, until = _window(hours)
    rows = queries.stage_rows(db, scope, since, until)
    traces = queries.trace_rows(db, scope, since, until)
    n = len(traces)
    by_stage: dict[str, dict] = {}
    for r in rows:
        e = by_stage.setdefault(r["stage"], {"traces": set(), "bases": set()})
        e["traces"].add(r["trace_id"])
        e["bases"].add(r["ts_basis"])
    out = []
    for key, label, required in STAGES:
        e = by_stage.get(key)
        out.append({"stage": key, "label": label, "required": required,
                    "observed_traces": len(e["traces"]) if e else 0,
                    "observed_share": round(len(e["traces"]) / n, 4) if (e and n) else (0.0 if n else None),
                    "timing_basis": sorted(e["bases"]) if e else []})
    return {"scope": scope.label, "traces": n, "stages": out}
