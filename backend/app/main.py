import threading
import time
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    admin_dashboard, analytics, assets, conversations, audit as audit_api, chat, collections, diagnostics as diagnostics_api, entities, evaluate, feedback, guardrails as guardrails_api, mcp,
    metrics, progress, summarize, traces, upload, usage,
)
from app.api.upload import upload_file_path
from app.auth.deps import get_current_user_optional, require_ops_access, tenant_scope
from app.auth.router import router as auth_router
from app.core.config import get_settings
from app.core.logger import get_logger, setup_logging
from app.core.hardening import RequestBodyLimitMiddleware, SecurityHeadersMiddleware, validate_production_settings
from app.core.llm_global_slots import get_global_slots
from app.core.llm_governor import get_governor
from app.core.llm_ledger import get_ledger
from app.core.token_budget import GLOBAL_STATS
from app.core.versions import rag_versions
from app.core.rate_limit import RateLimitMiddleware
from app.telemetry.middleware import TelemetryMiddleware

setup_logging()
logger = get_logger(__name__)
settings = get_settings()

# The interactive API docs list every route and load their UI from a CDN: useful in
# development, reconnaissance material in production (and a script-src exception).
_expose_docs = not settings.is_production
app = FastAPI(
    title="Evaluation-Driven RAG Platform",
    description="RAG chatbot platform with Ragas-style evaluation and an MCP allow/block gate.",
    version="1.0.0",
    docs_url="/docs" if _expose_docs else None,
    redoc_url="/redoc" if _expose_docs else None,
    openapi_url="/openapi.json" if _expose_docs else None,
)

# Request-size limit. Added first so it is the INNERMOST layer: a 413 still passes
# back through CORS (the browser can read it), while it runs before any route
# touches the body (FastAPI spools a multipart upload to disk before it checks who
# is asking).
app.add_middleware(
    RequestBodyLimitMiddleware,
    upload_bytes=int(settings.max_upload_mb) * 1024 * 1024,
    bulk_bytes=int(settings.max_bulk_total_mb) * 1024 * 1024,
    json_bytes=int(settings.max_json_body_mb) * 1024 * 1024,
)

# Credentials are allowed, so the method and header lists are explicit rather
# than "*": a wildcard with credentials is the combination to avoid.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization", "Content-Type", "X-Admin-Token", "X-Request-Id", "Accept",
        "X-CSRF-Token", "X-Token-Delivery",
    ],
)

app.add_middleware(
    SecurityHeadersMiddleware, hsts=settings.is_production,
)

if settings.rate_limit_enabled:
    app.add_middleware(
        RateLimitMiddleware,
        max_requests=settings.rate_limit_per_minute,
        window_seconds=60.0,
        trusted_proxies=settings.trusted_proxies,
    )

# Added LAST, which in Starlette makes it the OUTERMOST middleware — so a
# rate-limit rejection, a CORS preflight, or an exception raised inside another
# middleware is still recorded. Anything added after this would be invisible to
# analytics.
if settings.telemetry_enabled:
    app.add_middleware(TelemetryMiddleware)

app.include_router(auth_router)
app.include_router(collections.router)
app.include_router(upload.router)
app.include_router(assets.router)
app.include_router(chat.router)
app.include_router(summarize.router)
app.include_router(evaluate.router)
app.include_router(traces.router)
app.include_router(mcp.router)
app.include_router(metrics.router)
app.include_router(feedback.router)
app.include_router(analytics.router)
app.include_router(usage.router)
app.include_router(progress.router)
app.include_router(entities.router)
app.include_router(audit_api.router)
app.include_router(guardrails_api.router)
app.include_router(admin_dashboard.router)
app.include_router(diagnostics_api.router)
app.include_router(conversations.router)


@app.on_event("startup")
def _validate_security() -> None:
    """First startup hook: in APP_ENV=production an open configuration stops the
    process here, before it can serve a single request."""
    validate_production_settings(settings)


@app.on_event("startup")
def _start_retention() -> None:
    """Prune stores past their retention window now and then every
    RETENTION_INTERVAL_HOURS, so a long-running server honours the window rather
    than only the day it was last restarted."""
    from app.services.retention import RetentionScheduler

    scheduler = RetentionScheduler(settings, extra=[_purge_old_telemetry, _purge_old_diagnostics, _start_storage_maintenance])
    scheduler.start()
    app.state.retention = scheduler


@app.on_event("startup")
def _recover_pending_traces() -> None:
    """A summary that was running when the process stopped left a pending trace
    (see ObservabilityService.persist_pending). Finalize it so a client polling it
    gets an answer instead of waiting for one that will never come."""
    try:
        from app.db.metadata_store import get_metadata_store

        n = get_metadata_store().fail_pending_traces(
            "This request was interrupted by a server restart. Please try again."
        )
        if n:
            logger.warning("Finalized %d pending trace(s) interrupted by a restart.", n)
        from app.services.progress import ProgressTracker

        ProgressTracker.reap_orphans()
    except Exception:  # noqa: BLE001 - never block startup on housekeeping
        logger.warning("Pending-trace recovery failed.", exc_info=True)


@app.on_event("shutdown")
def _stop_recovery() -> None:
    stop = getattr(app.state, "ingestion_recovery_stop", None)
    if stop is not None:
        stop.set()


@app.on_event("shutdown")
def _stop_retention() -> None:
    scheduler = getattr(app.state, "retention", None)
    if scheduler is not None:
        scheduler.stop()


@app.on_event("startup")
def _recover_ingestions() -> None:
    """Documents left `processing` by a restart would otherwise stay that way
    forever (nothing is running them any more). Mark them failed with a clear
    reason, unless another replica is demonstrably still working on them."""
    try:
        from app.db.metadata_store import get_metadata_store
        from app.services.ingestion.recovery import (
            recover_interrupted_ingestions, start_periodic_recovery,
        )

        store = get_metadata_store()
        n = recover_interrupted_ingestions(store)
        if n:
            logger.warning("Marked %d interrupted ingestion(s) as failed on startup.", n)
        # Also re-check periodically: a sibling that crashes later, or one whose
        # liveness key had not yet expired at this moment, is reconciled too.
        app.state.ingestion_recovery_stop = start_periodic_recovery(store)
    except Exception:  # noqa: BLE001 — recovery must never block startup
        logger.warning("Startup ingestion recovery failed.", exc_info=True)


@app.on_event("startup")
def _warm_inference() -> None:
    """Pay the first-use costs of the model-call path (TLS context, tokenizer, window probe) in the
    background, so the first user request does not spend its deadline on them."""
    if not getattr(settings, "inference_warmup_enabled", True):
        return

    def _run() -> None:
        try:
            from app.core.inference_warmup import warm_inference_path

            logger.info("Inference warm-up: %s", warm_inference_path(settings))
        except Exception:  # noqa: BLE001
            logger.warning("Inference warm-up failed; the first requests will be slower.", exc_info=True)

    import threading

    threading.Thread(target=_run, name="inference-warmup", daemon=True).start()


@app.on_event("startup")
def _warm_vector_index() -> None:
    """Pre-load the biggest vector partitions in a background thread (never blocks startup)."""
    if not getattr(settings, "vector_warmup_enabled", True):
        return

    def _run() -> None:
        try:
            from app.db.vector_store import get_vector_store

            result = get_vector_store().warm(
                max_partitions=int(getattr(settings, "vector_warmup_max_partitions", 8)),
            )
            logger.info("Vector index warm-up: %s", result)
        except Exception:  # noqa: BLE001
            logger.warning("Vector index warm-up failed; first queries will be slower.", exc_info=True)

    import threading

    threading.Thread(target=_run, name="vector-warmup", daemon=True).start()


@app.on_event("startup")
def _start_telemetry() -> None:
    """Create the telemetry schema and start the background writer.

    Every step is best-effort: a telemetry database that cannot be reached must
    leave the application fully serving requests, just without analytics (§17).
    """
    _warn_on_security_posture()
    if not settings.telemetry_enabled:
        logger.info("Telemetry is disabled (TELEMETRY_ENABLED=false).")
        return
    try:
        from app.db.sql import init_db
        from app.telemetry.tracker import get_tracker

        init_db()
        get_tracker().start()
    except Exception:  # noqa: BLE001 — never block startup on telemetry
        logger.exception(
            "Telemetry initialization failed; the application will run without analytics."
        )
        return

    _warn_on_open_analytics()
    _purge_old_telemetry()


@app.on_event("startup")
def _start_storage_maintenance() -> None:
    """Delete raw uploaded source files past the configured retention window
    (disabled by default). Only the ORIGINAL upload is touched — the index
    (vectors, nodes, FTS) and extracted image assets are untouched, so a
    pruned document stays fully searchable and answerable. Only re-parsing
    that exact document from scratch (e.g. after a chunking setting change)
    would require re-uploading it."""
    if settings.upload_retention_days <= 0:
        return
    try:
        import time

        from app.db.metadata_store import get_metadata_store
        from app.models.schemas import DocumentStatus

        store = get_metadata_store()
        cutoff = time.time() - settings.upload_retention_days * 86400
        removed = 0
        for collection in store.list_collections():
            for document in store.list_documents(collection.id):
                # Only READY documents: a still-processing document's raw file
                # is what ingestion is currently reading, and a FAILED one may
                # still be retried from its saved upload.
                if document.status != DocumentStatus.READY or document.created_at >= cutoff:
                    continue
                path = upload_file_path(document.id, document.filename)
                try:
                    if path.exists():
                        path.unlink()
                        removed += 1
                except OSError:
                    logger.warning("Could not remove aged upload for document %s", document.id)
        if removed:
            logger.info(
                "Removed %d raw upload file(s) older than %d day(s) (index and assets untouched).",
                removed, settings.upload_retention_days,
            )
    except Exception:  # noqa: BLE001 — never block startup on maintenance
        logger.warning("Upload retention purge failed", exc_info=True)


def _warn_on_open_analytics() -> None:
    """Warn when admin-only endpoints cannot be used by anyone.

    Admin gating no longer has an open fallback, so with no ANALYTICS_ADMIN_TOKEN
    the only way into /api/analytics/* and /api/auth/admin/* is an admin account.
    Warn when that is impossible to reach (auth off or no admin email configured).
    """
    if not settings.analytics_admin_token and not settings.auth_usable:
        logger.warning(
            "No admin access is configured: enable authentication (JWT_SECRET) and run "
            "scripts/provision_admin.py, or set ANALYTICS_ADMIN_TOKEN. /api/analytics/* and "
            "/api/auth/admin/* refuse every caller until you do."
        )
    if settings.auth_enabled and not settings.jwt_secret:
        logger.error(
            "AUTH_ENABLED=true but JWT_SECRET is unset: login/registration and every "
            "protected endpoint will return 503 until it is set."
        )
    if settings.auth_admin_emails:
        logger.warning(
            "AUTH_ADMIN_EMAILS is set but no longer honoured (it let whoever registered an "
            "address first become super_admin). Create administrators with "
            "scripts/provision_admin.py."
        )
    _auth_housekeeping()


def _auth_housekeeping() -> None:
    """Warn when nobody can administer the platform, and drop dead sessions and
    old login-attempt rows. Best effort: never blocks startup."""
    try:
        from app.auth.service import AuthService
        from app.auth.sessions import SessionService
        from app.auth.throttle import LoginThrottle
        from app.db.sql import init_db, session_scope

        if not settings.auth_usable:
            return
        init_db()
        db = session_scope()
        try:
            if not AuthService.has_super_admin(db) and not settings.analytics_admin_token:
                logger.warning(
                    "No super_admin account exists. Create one with: "
                    "python scripts/provision_admin.py --email you@example.org"
                )
            SessionService.purge(db)
            LoginThrottle.purge(db)
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - housekeeping must never block startup
        logger.warning("Auth housekeeping failed.", exc_info=True)


@app.on_event("startup")
def _warm_guardrails() -> None:
    """Load the tokenizer and the policy now, so the first user's question does not pay ~1 s for it
    (measured on a live server). Best effort: a failure here only means a slower first request."""
    try:
        from app.guardrails import get_guardrails

        get_guardrails().check_input("warm up")
    except Exception:  # noqa: BLE001
        logger.warning("Guardrail warm-up failed.", exc_info=True)


@app.on_event("startup")
def _warm_cross_encoder() -> None:
    """With RERANK_BACKEND=cross_encoder, load the model at startup instead of on the
    first question (several seconds on CPU). Best effort, like the guardrail warm-up."""
    if get_settings().rerank_backend not in ("cross_encoder", "onnx"):
        return
    try:
        from app.services.reranking.cross_encoder import get_cross_encoder

        get_cross_encoder(get_settings()).warm_up()
    except Exception:  # noqa: BLE001
        logger.warning("Cross-encoder warm-up failed; the first rerank will load it.", exc_info=True)


def _warn_on_security_posture() -> None:
    """Say plainly which protections are actually active.

    Both switches ship inert for backward compatibility, which is defensible
    only if an operator is told. Silence would let a deployment believe it has
    RBAC because the endpoints exist.
    """
    if not settings.rbac_enabled:
        if settings.auth_usable:
            logger.warning(
                "RBAC_ENABLED=false, but authentication is on, so permissions ARE enforced. "
                "Set RBAC_ENABLED=true to make that explicit."
            )
        else:
            logger.error(
                "RBAC_ENABLED=false and authentication is off: knowledge-base visibility, "
                "per-document grants and role permissions are NOT enforced and every caller is "
                "anonymous. This is only acceptable on a single-user development machine."
            )
    if not settings.vector_index_partitioned:
        logger.warning(
            "VECTOR_INDEX_PARTITIONED=false: every knowledge base shares one vector index "
            "and is separated by a metadata filter, which on this Chroma version costs "
            "O(matched set) per query (measured: 1144ms P50 vs 8.7ms partitioned on a "
            "6k-vector corpus). Run scripts/migrate_vector_partitions.py, then enable it."
        )


def _purge_old_diagnostics() -> None:
    """Drop stage records past DIAG_RETENTION_DAYS (0 keeps them)."""
    try:
        from datetime import datetime, timedelta, timezone

        from app.db.sql import session_scope
        from app.diagnostics.config import get_diag_settings
        from app.diagnostics.store import purge_before

        days = get_diag_settings().retention_days
        if days <= 0:
            return
        with session_scope() as session:
            removed = purge_before(session, datetime.now(timezone.utc) - timedelta(days=days))
            session.commit()
        if removed:
            logger.info("Purged %d diagnostics row(s) older than %g days.", removed, days)
    except Exception:  # noqa: BLE001
        logger.warning("Diagnostics retention purge failed", exc_info=True)


@app.on_event("startup")
def _start_diagnostics_alerts() -> None:
    from app.diagnostics.scheduler import AlertScheduler

    scheduler = AlertScheduler()
    if scheduler.start():
        app.state.diag_alerts = scheduler


@app.on_event("shutdown")
def _stop_diagnostics_alerts() -> None:
    scheduler = getattr(app.state, "diag_alerts", None)
    if scheduler is not None:
        scheduler.stop()


def _purge_old_telemetry() -> None:
    """Drop telemetry past the retention window (disabled by default)."""
    if settings.telemetry_retention_days <= 0:
        return
    try:
        from datetime import datetime, timedelta, timezone

        from sqlalchemy import delete

        from app.db.sql import session_scope
        from app.telemetry.models import (
            TelemetryError, TelemetryEvent, TelemetryFeedback, TelemetryRequest,
        )

        cutoff = datetime.now(timezone.utc) - timedelta(days=settings.telemetry_retention_days)
        # Sessions are intentionally NOT purged here: they are few, small, and
        # their durations back long-range trend charts.
        with session_scope() as session:
            removed = 0
            for model in (TelemetryRequest, TelemetryEvent, TelemetryError, TelemetryFeedback):
                result = session.execute(delete(model).where(model.timestamp < cutoff))
                removed += result.rowcount or 0
            session.commit()
        if removed:
            logger.info(
                "Purged %d telemetry row(s) older than %d days.",
                removed, settings.telemetry_retention_days,
            )
    except Exception:  # noqa: BLE001
        logger.warning("Telemetry retention purge failed", exc_info=True)


@app.on_event("shutdown")
def _flush_observability() -> None:
    """Force-export any Langfuse spans still sitting in the batch exporter
    before the process exits (a no-op when Langfuse isn't enabled), then drain
    the telemetry writer so a short-lived process doesn't lose its last batch."""
    from app.services.observability.observability_service import get_observability_service

    get_observability_service().flush()

    if settings.telemetry_enabled:
        try:
            from app.telemetry.tracker import get_tracker

            get_tracker().stop()
        except Exception:  # noqa: BLE001
            logger.warning("Telemetry shutdown failed", exc_info=True)


_probe_cache: tuple[float, dict, bool] | None = None


def _probe_ttl() -> float:
    return float(getattr(settings, "health_probe_cache_seconds", 5.0) or 0.0)


_probe_lock = threading.Lock()


def _probe_dependencies() -> tuple[dict, bool]:
    """`_probe_dependencies_uncached`, remembered for a few seconds.

    /healthz-style endpoints are reachable without a credential, and the probe
    queries SQLite and Chroma. Without a short cache any anonymous caller could drive
    those queries as fast as they can send requests; with one, the cost is bounded to
    a probe every few seconds however hard the endpoint is hit."""
    global _probe_cache
    now = time.monotonic()
    cached = _probe_cache
    if cached is not None and now - cached[0] < _probe_ttl():
        return dict(cached[1]), cached[2]
    with _probe_lock:
        cached = _probe_cache
        if cached is not None and time.monotonic() - cached[0] < _probe_ttl():
            return dict(cached[1]), cached[2]
        info, ok = _probe_dependencies_uncached()
        _probe_cache = (time.monotonic(), info, ok)
        return dict(info), ok


def _probe_dependencies_uncached() -> tuple[dict, bool]:
    """Check what the app needs to serve a request. Returns (details, ok).

    Exception text never goes in the details: it can carry paths, hosts and
    connection strings, and this runs for callers who are not authenticated."""
    info: dict = {}
    ok = True
    try:
        from app.db.metadata_store import get_metadata_store
        from app.db.vector_store import get_vector_store

        info["documents"] = get_metadata_store().count_documents_by_status()
        vector_store = get_vector_store()
        info["vector_count"] = vector_store.count()
        # Whether this deployment is actually serving from partitions or still
        # falling back to the legacy shared index (~130x on query latency).
        partitions = vector_store.list_partitions()
        info["vector_index"] = {
            "partitioned": settings.vector_index_partitioned,
            "partitions": len(partitions),
            "partitioned_vectors": sum(p["count"] for p in partitions),
            "legacy_vectors": vector_store.collection.count(),
        }
    except Exception as exc:  # noqa: BLE001 - health must not 500
        logger.warning("Health check dependency probe failed: %s", exc)
        ok = False
        info["detail"] = "a dependency check failed; see the server logs"

    if getattr(settings, "redis_url", ""):
        from app.core import redis_client

        redis_ok = bool(redis_client.safely(lambda r: r.ping(), default=False))
        info["redis"] = "ok" if redis_ok else "unreachable"
        # Redis is an accelerator here, not a requirement: report it, but do not
        # take the whole service out of rotation because it is down.
    return info, ok


@app.get("/healthz")
def liveness() -> dict:
    """Liveness: the process is up and serving HTTP. Deliberately checks nothing
    else, so an orchestrator never restarts a healthy app because a dependency
    is slow."""
    return {"status": "ok"}


@app.get("/readyz")
def readiness(response: Response) -> dict:
    """Readiness: dependencies answer. 503 when they do not, so a load balancer
    stops routing here. Minimal body: it is reachable without authentication."""
    _, ok = _probe_dependencies()
    if not ok:
        response.status_code = 503
    return {"status": "ready" if ok else "not_ready"}


@app.get("/api/health")
def health(
    x_admin_token: Optional[str] = Header(default=None),
    user=Depends(get_current_user_optional),
) -> dict:
    """Health with detail for operators, a bare status for everyone else.

    The detail (versions, document counts, security posture, token-budget stats)
    is reconnaissance material, so it needs ops access, the same bar as the
    traces and metrics endpoints. A deployment with no usable auth stays open,
    like every other endpoint on it. Never raises: a degraded dependency is
    reported, not thrown."""
    deps, ok = _probe_dependencies()
    status_text = "ok" if ok else "degraded"
    try:
        identity = require_ops_access(x_admin_token, user)
    except HTTPException:
        return {"status": status_text}
    if tenant_scope(identity) is not None:
        # The detail below (document and vector totals, model versions, security
        # posture) describes the whole platform, every tenant included. A manager or
        # tenant admin has operational access to THEIR tenant, not to that.
        return {"status": status_text}

    info: dict = {
        "status": status_text,
        "embedding_version": settings.embedding_version,
        # The versions that determine what a given answer WAS (see core/versions).
        "versions": rag_versions(settings),
        # Token-budget monitoring: peak prompt size vs the window, near-limit and
        # over-budget calls, and provider-reported context overflows.
        "token_budget": {
            "mode": getattr(settings, "llm_budget_guard", "warn"),
            **GLOBAL_STATS.snapshot(),
        },
        # Every model call by purpose (generation, rerank, judge, claims, follow-ups, summarization...):
        # calls, tokens, queue vs provider time, p50/p95, tokens/s, and cache hits kept separate.
        "llm_calls": get_ledger().snapshot(),
        # Admission control: per-purpose slots, queues, rejections, the breaker, abandoned work, and the
        # cross-worker (Redis) limit's state. THIS worker's view -- each worker has its own counters, the
        # shared limits live in Redis.
        "llm_governor": {**get_governor().snapshot(), "shared": get_global_slots().snapshot()},
        # Which orchestrator is actually serving (the two differ in behaviour).
        "workflow_backend": settings.workflow_backend,
        "security": {
            "auth_enabled": settings.auth_usable,
            "rbac_enabled": settings.rbac_enabled,
            "analytics_protected": bool(settings.analytics_admin_token),
            "environment": settings.app_env,
        },
        **deps,
    }
    try:
        from app.core.model_context import resolve_context_window
        from app.services.retrieval.retrieval_cache import get_caches

        info["context_window"] = resolve_context_window(settings).as_dict()
        info["caches"] = get_caches().stats()
        from app.core import cache_service

        if cache_service.configured():
            # Counters only (no Redis memory / keyspace detail on a public probe; the admin diagnostics panel has it).
            tier = cache_service.metrics().snapshot()["categories"]
            info["cache_tier"] = {
                "available": cache_service.get_cache().available(),
                "categories": {
                    n: {k: c[k] for k in ("hit", "miss", "hit_rate", "bypass", "error")}
                    for n, c in tier.items() if n in cache_service.CATEGORIES
                },
            }
    except Exception as exc:  # noqa: BLE001
        logger.debug("Health check optional probe failed: %s", exc)
    return info
