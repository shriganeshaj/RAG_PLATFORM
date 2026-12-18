"""
Token/latency usage dashboard API.

Lives under the existing admin-gated analytics namespace rather than growing
`analytics.py` further: reuses its date-range handling (`get_date_range`,
`DateRange`) and admin gate (`require_platform_admin`) directly, so a usage query is
filtered and authorized identically to every other analytics endpoint.

One endpoint, same "one call feeds the whole page" shape as
`analytics.overview` — totals, a time series switchable between daily and
monthly granularity, and the top consumers (users, models).
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.analytics import DateRange, get_date_range
from app.auth.deps import get_db, require_platform_admin
from app.telemetry import metrics

router = APIRouter(prefix="/api/analytics/usage", tags=["usage"])


@router.get("/overview")
def usage_overview(
    window: DateRange = Depends(get_date_range),
    granularity: Literal["day", "month"] = Query(default="day"),
    db: Session = Depends(get_db),
    _admin=Depends(require_platform_admin),
) -> dict[str, Any]:
    """Token/request/latency totals, a daily-or-monthly series, and the top
    users and models by token consumption for the selected window."""
    return {
        "range": window.as_dict(),
        "granularity": granularity,
        "totals": metrics.usage_totals(db, window.start, window.end),
        "over_time": metrics.usage_over_time(db, window.start, window.end, granularity),
        "top_users": metrics.top_users_by_tokens(db, window.start, window.end),
        "top_models": metrics.top_models_by_tokens(db, window.start, window.end),
    }
