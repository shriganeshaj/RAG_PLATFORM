"""Compose the read models, the baseline choice and the rule sets into one analysis.

The only module that knows how a window, a baseline and the rules fit together; the API and the
optional background alert evaluator both call `analyze()`, so what the dashboard shows and what an
alert says come from the same computation.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logger import get_logger
from app.diagnostics import analyzer, queries, regression
from app.diagnostics.config import get_diag_settings
from app.diagnostics.findings import SEVERITIES, Finding
from app.diagnostics.models import DiagBaseline
from app.diagnostics.queries import Scope

logger = get_logger(__name__)


def window(hours: int, now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    until = now or datetime.now(timezone.utc)
    return until - timedelta(hours=hours), until


def active_baseline(session: Session, scope: Scope) -> Optional[tuple[DiagBaseline, dict]]:
    row = session.scalars(
        select(DiagBaseline).where(DiagBaseline.scope == scope.label, DiagBaseline.active.is_(True))
        .order_by(DiagBaseline.id.desc())
    ).first()
    if row is None:
        return None
    try:
        return row, json.loads(row.payload)
    except ValueError:
        return None


def pin_baseline(session: Session, scope: Scope, since: datetime, until: datetime, name: str, created_by: str) -> dict:
    """Freeze the window's per-stage samples and rates as the reference future windows are judged against."""
    rows = queries.stage_rows(session, scope, since, until)
    traces = queries.trace_rows(session, scope, since, until)
    stats = queries.stage_statistics(rows)
    health = queries.pipeline_health(traces, stats)
    groups = queries.model_call_stats(session, scope, since, until)["groups"]
    payload = regression.build_baseline(rows, health, groups)
    payload["source"] = f"pinned:{name}"
    payload["pinned_samples"] = {"traces": len(traces), "stage_rows": len(rows)}
    for old in session.scalars(select(DiagBaseline).where(DiagBaseline.scope == scope.label, DiagBaseline.active.is_(True))):
        old.active = False
    row = DiagBaseline(name=name[:80], scope=scope.label, created_by=created_by[:64], window_start=since, window_end=until,
                       active=True, payload=json.dumps(payload, separators=(",", ":")))
    session.add(row)
    session.commit()
    return {"id": row.id, "name": row.name, "scope": row.scope, "traces": len(traces), "stage_rows": len(rows),
            "window_start": since.isoformat(), "window_end": until.isoformat()}


def _loads_list(text: str) -> list:
    try:
        value = json.loads(text or "[]")
        return value if isinstance(value, list) else []
    except ValueError:
        return []


def _severity_key(f: Finding) -> tuple:
    return (-SEVERITIES.index(f.severity) if f.severity in SEVERITIES else 0, f.stage, f.rule)


def analyze(session: Session, scope: Scope, since: datetime, until: datetime, *, baseline: str = "auto") -> dict:
    """baseline: "auto" (pinned if any, else the equally long window before `since`), "pinned", "prior", "none"."""
    cfg = get_diag_settings()
    rows = queries.stage_rows(session, scope, since, until)
    traces = queries.trace_rows(session, scope, since, until)
    stats = queries.stage_statistics(rows)
    health = queries.pipeline_health(traces, stats)
    model = queries.model_call_stats(session, scope, since, until)

    findings, insufficient = analyzer.analyze_window(rows, traces, health, model["groups"], cfg)

    sample_traces: dict[str, list[str]] = {}
    for r in sorted(rows, key=lambda r: -(r["duration_ms"] or 0)):
        sample_traces.setdefault(r["stage"], [])
        if len(sample_traces[r["stage"]]) < 5 and r["trace_id"] not in sample_traces[r["stage"]]:
            sample_traces[r["stage"]].append(r["trace_id"])

    base_info: dict = {"used": "none"}
    base_payload: Optional[dict] = None
    pinned = active_baseline(session, scope) if baseline in ("auto", "pinned") else None
    if pinned is not None:
        row, base_payload = pinned
        base_info = {"used": "pinned", "name": row.name, "id": row.id,
                     "created_at": (row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)).isoformat(),
                     "window": [row.window_start.isoformat() if row.window_start else None, row.window_end.isoformat() if row.window_end else None]}
        base_payload.setdefault("source", f"pinned:{row.name}")
    elif baseline in ("auto", "prior"):
        span = until - since
        prior_rows = queries.stage_rows(session, scope, since - span, since)
        if prior_rows:
            prior_traces = queries.trace_rows(session, scope, since - span, since)
            prior_stats = queries.stage_statistics(prior_rows)
            prior_health = queries.pipeline_health(prior_traces, prior_stats)
            prior_groups = queries.model_call_stats(session, scope, since - span, since)["groups"]
            base_payload = regression.baseline_from_prior_rows(prior_rows, prior_health, prior_groups)
            base_info = {"used": "prior_window", "window": [(since - span).isoformat(), since.isoformat()],
                         "traces": len(prior_traces)}
        else:
            base_info = {"used": "none", "reason": "no pinned baseline and no data in the preceding window"}
    elif baseline == "pinned":
        base_info = {"used": "none", "reason": "no baseline has been pinned for this scope"}

    by_fallback: dict[str, list[str]] = {}
    by_status: dict[str, list[str]] = {}
    for t in traces:                                   # newest first
        by_status.setdefault(t.status, [])
        if len(by_status[t.status]) < 5:
            by_status[t.status].append(t.trace_id)
        for code in _loads_list(t.fallbacks):
            by_fallback.setdefault(code, [])
            if len(by_fallback[code]) < 5:
                by_fallback[code].append(t.trace_id)

    if base_payload is not None:
        reg, insuff = regression.detect_window_regressions(rows, health, base_payload, cfg, sample_traces, by_fallback, by_status)
        findings += reg
        insufficient += insuff
        mf, mi = analyzer.detect_model_regressions(model["groups"], base_payload, cfg)
        findings += mf
        insufficient += mi

    findings.sort(key=_severity_key)
    return {
        "scope": scope.label, "window": {"since": since.isoformat(), "until": until.isoformat()},
        "samples": {"traces": len(traces), "stage_rows": len(rows), "truncated": len(rows) >= cfg.max_window_rows},
        "baseline": base_info,
        "findings": [f.as_dict() for f in findings],
        "insufficient_data": insufficient,
        "counts": {s: sum(1 for f in findings if f.severity == s) for s in SEVERITIES},
        "note": ("Findings are hypotheses: each names what was measured and what to check, not a verified root cause. "
                 "Comparisons with too few samples are listed under insufficient_data, never silently passed."),
        "_findings": findings, "_rows": rows, "_traces": traces, "_stats": stats, "_health": health, "_model": model,
    }


def public(result: dict) -> dict:
    """The analysis without the internal row lists (used by API responses)."""
    return {k: v for k, v in result.items() if not k.startswith("_")}


def evaluate_and_alert(session: Session, scope: Scope, hours: int) -> dict:
    since, until = window(hours)
    result = analyze(session, scope, since, until)
    summary = regression.record_alerts(session, scope.label, result["_findings"])
    return {**summary, "findings": len(result["_findings"])}
