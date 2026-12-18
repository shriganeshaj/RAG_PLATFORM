"""Durable, versioned, multi-worker-consistent MCP quality-gate thresholds.

Until now the thresholds lived in `MCPService` memory: a restart reset them to the environment defaults,
and with several workers a PUT changed ONE process while the others kept deciding with the old numbers
(so the same answer could be allowed on one worker and blocked on the next request).

Storage. One table on the application database (the same one as users, sessions, the audit log and the
guardrail policy; SQLite for a single host, PostgreSQL via `TELEMETRY_DB_URL` for a fleet). Every change is a
NEW ROW (`version` = previous + 1) and the previous row is marked inactive, so the table is itself the
audit history: who set what, when, and why. `UNIQUE(scope, version)` makes concurrent writers safe -- two
workers that both try to create version N+1 cannot both succeed; the loser gets a conflict and must re-read.
Platform-level changes are additionally written to the tamper-evident audit log by the API layer.

Scopes. `platform` applies to every tenant. `tenant:<id>` may only TIGHTEN (each threshold >= the platform
value); the effective value for a tenant is the per-field maximum, re-clamped at read time, so a hand-edited
row or a later platform change can never loosen what a tenant sees.

Safety floor. `faithfulness_min` can never be set below `MCP_FAITHFULNESS_FLOOR` (an environment setting,
not changeable through the API): a gate at 0 admits answers the evaluator found wholly unfaithful.

Consistency across workers. Readers cache the effective value for `MCP_CONFIG_CACHE_TTL_S` (default 2 s) and,
when Redis is configured, also compare a revision counter that every write bumps, so a change is visible to
every worker on its next decision instead of after the TTL. Without Redis the bound is the TTL. If the
database cannot be read, the last good value is used (marked stale), else the environment defaults -- the
gate never disappears and never raises into an answer.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text, UniqueConstraint, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Mapped, mapped_column

from app.auth.models import utcnow
from app.core import redis_client
from app.core.logger import get_logger
from app.db.sql import Base, session_scope
from app.models.schemas import MCPThresholds

logger = get_logger(__name__)

PLATFORM = "platform"
DEFAULT_FAITHFULNESS_FLOOR = 0.10


class GateConfigError(ValueError):
    """A threshold set that must not be stored (out of range, below the safety floor, or loosening)."""


class GateConfigConflict(RuntimeError):
    """The configuration changed under the writer (stale `expected_version`, or a concurrent writer won)."""


class QualityGateConfigRow(Base):
    __tablename__ = "quality_gate_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    config_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(80), nullable=False)               # "platform" | "tenant:<id>"
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    context_precision_min: Mapped[float] = mapped_column(Float, nullable=False)
    faithfulness_min: Mapped[float] = mapped_column(Float, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")

    __table_args__ = (
        UniqueConstraint("scope", "version", name="uq_qgc_scope_version"),
        Index("ix_qgc_scope_active", "scope", "active"),
    )


@dataclass(frozen=True)
class GateVersion:
    scope: str
    version: int
    thresholds: MCPThresholds
    updated_by: str = ""
    updated_at: Optional[str] = None
    config_id: str = ""
    reason: str = ""

    def as_dict(self) -> dict:
        return {
            "config_id": self.config_id, "scope": self.scope, "version": self.version,
            "context_precision_min": self.thresholds.context_precision_min,
            "faithfulness_min": self.thresholds.faithfulness_min,
            "updated_by": self.updated_by, "updated_at": self.updated_at, "reason": self.reason,
        }


@dataclass(frozen=True)
class Effective:
    thresholds: MCPThresholds
    label: str                       # "platform:v3" or "platform:v3|tenant:acme:v2" or "env-defaults"
    stale: bool = False


def tenant_scope_name(tenant_id: str) -> str:
    return f"tenant:{tenant_id}"


# ------------------------------------------------------------------------------------- settings
def _settings():
    from app.core.config import get_settings

    return get_settings()


def env_defaults() -> MCPThresholds:
    s = _settings()
    return MCPThresholds(
        context_precision_min=float(getattr(s, "mcp_context_precision_min", 0.0)),
        faithfulness_min=float(getattr(s, "mcp_faithfulness_min", 0.5)),
    )


def faithfulness_floor() -> float:
    return float(getattr(_settings(), "mcp_faithfulness_floor", DEFAULT_FAITHFULNESS_FLOOR))


# ------------------------------------------------------------------------------------ validation
def validate(scope: str, candidate: MCPThresholds, platform: Optional[MCPThresholds] = None) -> None:
    """Raise GateConfigError for anything that must not be stored. (Range is also enforced by the schema.)"""
    for name in ("context_precision_min", "faithfulness_min"):
        value = getattr(candidate, name)
        if not (0.0 <= float(value) <= 1.0) or value != value:                    # NaN fails both
            raise GateConfigError(f"{name} must be between 0 and 1.")
    floor = faithfulness_floor()
    if candidate.faithfulness_min < floor:
        raise GateConfigError(
            f"faithfulness_min cannot be below the platform safety floor ({floor:.2f}): a gate that low "
            "admits answers the evaluator found unfaithful."
        )
    if scope != PLATFORM:
        base = platform or env_defaults()
        for name in ("context_precision_min", "faithfulness_min"):
            if getattr(candidate, name) < getattr(base, name):
                raise GateConfigError(
                    f"{name} would loosen the platform value ({getattr(base, name)}); a tenant may only tighten it."
                )


# --------------------------------------------------------------------------------------- storage
_table_ready = False
_table_lock = threading.Lock()


def ensure_table() -> None:
    global _table_ready
    if _table_ready:
        return
    with _table_lock:
        if _table_ready:
            return
        from app.db.sql import get_engine

        Base.metadata.create_all(bind=get_engine(), tables=[QualityGateConfigRow.__table__])
        _table_ready = True


def reset_for_tests() -> None:
    global _table_ready
    _table_ready = False
    _cache.clear()


def _to_version(row: QualityGateConfigRow) -> GateVersion:
    return GateVersion(
        scope=row.scope, version=row.version,
        thresholds=MCPThresholds(context_precision_min=row.context_precision_min, faithfulness_min=row.faithfulness_min),
        updated_by=row.updated_by or "", updated_at=row.updated_at.isoformat() if row.updated_at else None,
        config_id=row.config_id, reason=row.reason or "",
    )


def current(scope: str) -> Optional[GateVersion]:
    ensure_table()
    with session_scope() as db:
        row = db.execute(
            select(QualityGateConfigRow).where(QualityGateConfigRow.scope == scope, QualityGateConfigRow.active.is_(True))
            .order_by(QualityGateConfigRow.version.desc()).limit(1)
        ).scalar_one_or_none()
        return _to_version(row) if row is not None else None


def history(scope: str, limit: int = 50) -> list[dict]:
    ensure_table()
    with session_scope() as db:
        rows = db.execute(
            select(QualityGateConfigRow).where(QualityGateConfigRow.scope == scope)
            .order_by(QualityGateConfigRow.version.desc()).limit(max(1, min(limit, 500)))
        ).scalars().all()
        return [{**_to_version(r).as_dict(), "active": bool(r.active)} for r in rows]


def _save_once(scope, thresholds, updated_by, reason, expected_version) -> GateVersion:
    with session_scope() as db:
        row = db.execute(
            select(QualityGateConfigRow).where(QualityGateConfigRow.scope == scope, QualityGateConfigRow.active.is_(True))
            .order_by(QualityGateConfigRow.version.desc()).limit(1)
        ).scalar_one_or_none()
        current_version = row.version if row is not None else 0
        if expected_version is not None and expected_version != current_version:
            raise GateConfigConflict(
                f"{scope} is at version {current_version}, not {expected_version}; reload and retry."
            )
        now = utcnow()
        if row is not None:
            db.execute(update(QualityGateConfigRow).where(QualityGateConfigRow.id == row.id).values(active=False, updated_at=now))
        new = QualityGateConfigRow(
            config_id=str(uuid.uuid4()), scope=scope, version=current_version + 1,
            context_precision_min=float(thresholds.context_precision_min),
            faithfulness_min=float(thresholds.faithfulness_min),
            active=True, created_at=now, updated_at=now, updated_by=(updated_by or "")[:64], reason=(reason or "")[:500],
        )
        db.add(new)
        try:
            db.commit()
        except Exception:
            db.rollback()
            raise
        return _to_version(new)


def save(
    scope: str, thresholds: MCPThresholds, *, updated_by: str, reason: str = "",
    expected_version: Optional[int] = None,
) -> GateVersion:
    """Create the next version of `scope`'s configuration, atomically.

    `expected_version` (optional) is optimistic concurrency: the write only succeeds if the active version is
    still that one (0 = "no row yet"). Without it the write is last-writer-wins but still serialised by
    UNIQUE(scope, version): two simultaneous writers cannot both create the same version."""
    ensure_table()
    platform = None
    if scope != PLATFORM:
        cur = current(PLATFORM)
        platform = cur.thresholds if cur else env_defaults()
    validate(scope, thresholds, platform)
    # Without an expected_version this is last-writer-wins, but still serialised: a writer that loses the
    # UNIQUE(scope, version) race simply takes the next version. With one, losing the race (or a stale
    # version) is reported, because the caller asked to build on a specific state.
    attempts = 1 if expected_version is not None else 8
    for attempt in range(attempts):
        try:
            result = _save_once(scope, thresholds, updated_by, reason, expected_version)
            break
        except IntegrityError as exc:
            if attempt + 1 >= attempts:
                raise GateConfigConflict(f"{scope} was changed by another writer; reload and retry.") from exc
            time.sleep(0.01 * (attempt + 1))
        except OperationalError as exc:             # SQLite "database is locked" under a write burst
            if attempt + 1 >= attempts:
                raise GateConfigConflict(f"{scope} could not be written right now; retry.") from exc
            time.sleep(0.05 * (attempt + 1))
    _bump_revision()
    return result


# ------------------------------------------------------------------------- cross-worker freshness
_cache: dict = {}
_cache_lock = threading.Lock()


def _rev_key() -> str:
    return redis_client.key("mcp", "gate", "rev")


def _redis_revision() -> Optional[str]:
    value = redis_client.safely(lambda r: r.get(_rev_key()), default=None)
    return None if value is None else str(value)


def _bump_revision() -> None:
    with _cache_lock:
        _cache.clear()
    redis_client.safely(lambda r: r.incr(_rev_key()))


def effective(tenant_id: Optional[str] = None) -> Effective:
    """The thresholds in force for `tenant_id` (None = platform), with a label naming the versions used."""
    key = tenant_id or ""
    ttl = float(getattr(_settings(), "mcp_config_cache_ttl_s", 2.0))
    rev = _redis_revision()
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
    if hit is not None and hit[0] > now and hit[1] == rev:
        return hit[2]
    try:
        plat = current(PLATFORM)
        base = plat.thresholds if plat else env_defaults()
        label = f"platform:v{plat.version}" if plat else "env-defaults"
        thresholds = base
        if tenant_id:
            ten = current(tenant_scope_name(tenant_id))
            if ten is not None:
                # tighten-only, re-checked here: a hand-edited row or a later platform change cannot loosen
                thresholds = MCPThresholds(
                    context_precision_min=max(base.context_precision_min, ten.thresholds.context_precision_min),
                    faithfulness_min=max(base.faithfulness_min, ten.thresholds.faithfulness_min),
                )
                label += f"|tenant:{tenant_id}:v{ten.version}"
        value = Effective(thresholds=thresholds, label=label)
    except Exception:  # noqa: BLE001 - the gate must never disappear or raise into an answer
        logger.warning("Could not read the quality-gate configuration; using the last good value.", exc_info=True)
        with _cache_lock:
            last = _cache.get(key)
        if last is not None:
            return Effective(last[2].thresholds, last[2].label, stale=True)
        return Effective(env_defaults(), "env-defaults", stale=True)
    with _cache_lock:
        _cache[key] = (now + ttl, rev, value)
    return value
