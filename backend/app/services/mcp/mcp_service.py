"""
Model Control Plane: the centralized gate that turns evaluation metrics into
an allow/block decision, applying configurable, dynamically-updatable
thresholds. Also keeps a rolling in-memory aggregate for the dashboard's MCP
panel (production swaps this for a real aggregation store — see
docs/ARCHITECTURE.md §6).
"""
from __future__ import annotations

import threading

from app.models.schemas import EvaluationMetrics, MCPDecisionResult, MCPThresholds

FALLBACK_MESSAGE = "I don't know based on the available information."


class MCPService:
    """
    Singleton-style service: one instance per process holds the current
    thresholds and aggregate counters. In production this state moves to a
    shared store (Redis/Postgres) so multiple API replicas see the same
    thresholds and aggregates.
    """

    def __init__(self, thresholds: MCPThresholds, settings=None, use_store: bool = False):
        self._lock = threading.Lock()
        self.thresholds = thresholds
        # use_store=True reads the thresholds from the durable, versioned store (services/mcp/gate_config.py)
        # on every decision (cached for a couple of seconds / until another worker bumps the revision), so
        # all workers agree and a restart keeps them. False keeps the original in-process behaviour, which
        # is what the many unit tests that build a service by hand rely on.
        self._use_store = use_store
        self._allowed_count = 0
        self._blocked_count = 0
        # Only used for evaluation_fail_closed — see decide(). Lazily
        # resolved rather than imported at module scope, matching this
        # file's existing pattern of importing app.core.config only inside
        # get_mcp_service().
        self._settings = settings

    def get_thresholds(self, tenant_id=None) -> MCPThresholds:
        if self._use_store:
            from app.services.mcp import gate_config

            return gate_config.effective(tenant_id).thresholds
        with self._lock:
            return self.thresholds

    def set_thresholds(self, thresholds: MCPThresholds) -> None:
        with self._lock:
            self.thresholds = thresholds

    def decide(self, metrics: EvaluationMetrics, tenant_id=None) -> MCPDecisionResult:
        decision = self._decide(metrics, tenant_id)
        with self._lock:
            if decision.allow:
                self._allowed_count += 1
            else:
                self._blocked_count += 1
        return decision

    def _decide(self, metrics: EvaluationMetrics, tenant_id=None) -> MCPDecisionResult:
        if self._use_store:
            from app.services.mcp import gate_config

            eff = gate_config.effective(tenant_id)
            thresholds, version = eff.thresholds, eff.label + ("|stale" if eff.stale else "")
        else:
            with self._lock:
                thresholds = self.thresholds
            version = "process-memory"

        applied = {
            "context_precision_min": thresholds.context_precision_min,
            "faithfulness_min": thresholds.faithfulness_min,
        }

        # Fail CLOSED on an evaluation failure by default (Section 14 of the
        # grounded-synthesis upgrade): a judge-call failure used to silently
        # default every metric to a neutral 0.5, which — compared against
        # mcp_faithfulness_min's own default of 0.5 with a strict `<` — always
        # passed. EvaluationMetrics.evaluation_status now distinguishes a
        # genuinely computed score from a failed one, so this check runs
        # BEFORE the threshold comparisons below rather than letting a
        # fabricated-looking score reach them. evaluation_fail_closed=False
        # restores the old fail-open behavior for anyone who depended on it.
        if metrics.evaluation_status == "failed" and self._fail_closed_enabled():
            decision = MCPDecisionResult(
                allow=False, reason="evaluation_failed", thresholds_applied=applied, config_version=version,
            )
        elif metrics.context_precision < thresholds.context_precision_min:
            decision = MCPDecisionResult(
                allow=False, reason="low_context_precision", thresholds_applied=applied, config_version=version
            )
        elif metrics.faithfulness < thresholds.faithfulness_min:
            decision = MCPDecisionResult(
                allow=False, reason="low_faithfulness", thresholds_applied=applied, config_version=version
            )
        else:
            decision = MCPDecisionResult(
                allow=True, reason="passed_thresholds", thresholds_applied=applied, config_version=version
            )

        return decision

    def aggregate_counts(self) -> tuple[int, int]:
        with self._lock:
            return self._allowed_count, self._blocked_count

    def _fail_closed_enabled(self) -> bool:
        if self._settings is not None:
            return bool(getattr(self._settings, "evaluation_fail_closed", True))
        from app.core.config import get_settings
        return bool(get_settings().evaluation_fail_closed)


_mcp_service: MCPService | None = None


def get_mcp_service() -> MCPService:
    global _mcp_service
    if _mcp_service is None:
        from app.core.config import get_settings

        settings = get_settings()
        _mcp_service = MCPService(
            MCPThresholds(
                context_precision_min=settings.mcp_context_precision_min,
                faithfulness_min=settings.mcp_faithfulness_min,
            ),
            settings=settings, use_store=bool(getattr(settings, "mcp_config_store_enabled", True)),
        )
    return _mcp_service
