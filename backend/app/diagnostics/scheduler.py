"""Optional background evaluation of the regression rules (DIAG_ALERT_INTERVAL_SECONDS > 0).

Off by default: alerts are always computable on demand (`POST /api/admin/diagnostics/alerts/evaluate`).
When enabled, one daemon thread per process evaluates the platform scope and every tenant that has
recent traces. Several workers evaluating at once is harmless: alerts are de-duplicated on
(scope, rule, stage), so the same condition updates one row.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select

from app.core.logger import get_logger
from app.diagnostics.config import get_diag_settings
from app.diagnostics.models import DiagTrace
from app.diagnostics.queries import Scope

logger = get_logger(__name__)


def evaluate_all_scopes(hours: Optional[int] = None) -> dict:
    from app.db.sql import session_scope
    from app.diagnostics import service

    cfg = get_diag_settings()
    hours = hours or cfg.alert_window_days * 24
    done = {}
    with session_scope() as session:
        since = datetime.now(timezone.utc) - timedelta(hours=hours * 2)
        tenants = [t for t in session.scalars(select(DiagTrace.tenant_id).where(DiagTrace.started_at >= since).distinct()) if t]
        for scope in [Scope(tenant_id=None)] + [Scope(tenant_id=t) for t in tenants]:
            try:
                done[scope.label] = service.evaluate_and_alert(session, scope, hours)
            except Exception:  # noqa: BLE001 — one scope failing must not stop the others
                session.rollback()
                logger.warning("Diagnostics alert evaluation failed for scope %s", scope.label, exc_info=True)
    return done


class AlertScheduler:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        interval = get_diag_settings().alert_interval_seconds
        if interval <= 0 or self._thread is not None:
            return False

        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    evaluate_all_scopes()
                except Exception:  # noqa: BLE001
                    logger.warning("Diagnostics alert loop iteration failed", exc_info=True)

        self._thread = threading.Thread(target=loop, name="diag-alerts", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
