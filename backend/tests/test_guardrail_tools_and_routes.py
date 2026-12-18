"""Phase 7 (tools/agents) and the authorization surface, as static audits.

This platform's LangGraph workflow is a FIXED pipeline of retrieval, generation and checking nodes. It
defines no tools: the model cannot call a function, run a command, read a file, query a database or
fetch a URL. So no tool registry, approval flow or agent sandbox is built (that would be machinery
guarding nothing). These tests are what keeps that true: they fail the moment someone adds a
capability that would need those controls, so the decision is made on purpose.
"""
import ast
import inspect
from pathlib import Path

import pytest
from fastapi.routing import APIRoute

from app.auth import deps as auth_deps
from app.main import app

APP = Path(__file__).resolve().parents[1] / "app"


def python_files():
    return [p for p in APP.rglob("*.py") if "__pycache__" not in p.parts]


def rel(path: Path) -> str:
    return path.relative_to(APP).as_posix()


def calls_in(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name):
                yield f.id, node
            elif isinstance(f, ast.Attribute):
                parts = []
                cur = f
                while isinstance(cur, ast.Attribute):
                    parts.append(cur.attr)
                    cur = cur.value
                if isinstance(cur, ast.Name):
                    parts.append(cur.id)
                yield ".".join(reversed(parts)), node


# ── no code execution, shell, or unsafe deserialisation ───────────────────────

FORBIDDEN_CALLS = {
    "eval", "exec", "os.system", "os.popen", "os.execv", "os.execvp", "os.spawnl", "pickle.loads", "pickle.load",
    "marshal.loads", "yaml.load", "subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_output",
    "subprocess.check_call", "__import__", "importlib.import_module",
}
# Reviewed exceptions (module, call). Adding one is a decision that needs a reason written next to it.
ALLOWED_CALLS: dict[tuple[str, str], str] = {}


def test_the_application_never_executes_code_or_shells_out():
    found = []
    for path in python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, node in calls_in(tree):
            if name in FORBIDDEN_CALLS and (rel(path), name) not in ALLOWED_CALLS:
                found.append(f"{rel(path)}:{node.lineno} {name}")
    assert not found, "Forbidden call(s) in application code:\n  " + "\n  ".join(found)


# ── outbound network: only the modules that talk to the configured model endpoint ──

NETWORK_MODULES = {"core/llm_client.py", "core/llm_providers.py", "core/model_context.py"}
NETWORK_IMPORTS = {"httpx", "requests", "urllib.request", "aiohttp", "socket", "http.client", "urllib3", "ftplib", "smtplib"}


def test_only_the_model_client_modules_open_outbound_connections():
    offenders = []
    for path in python_files():
        if rel(path) in NETWORK_MODULES:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                if n in NETWORK_IMPORTS or n.split(".")[0] in {"httpx", "requests", "aiohttp", "urllib3"}:
                    offenders.append(f"{rel(path)}:{node.lineno} imports {n}")
    assert not offenders, (
        "A new module makes outbound connections. If it fetches a URL that anything user-influenced can "
        "reach, it needs an allowlist and SSRF protection first:\n  " + "\n  ".join(offenders)
    )


def test_user_supplied_urls_are_never_fetched():
    """The model-client modules take their endpoint from settings; none of their function parameters is a URL
    that a request could set."""
    for module in NETWORK_MODULES:
        tree = ast.parse((APP / module).read_text(encoding="utf-8"))
        for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            for arg in fn.args.args + fn.args.kwonlyargs:
                assert arg.arg not in {"url", "uri", "endpoint_url", "target_url"} or fn.name.startswith("_") or fn.name in {"__init__", "redact_url"}, \
                    f"{module}:{fn.name} accepts a caller-chosen {arg.arg!r}"


# ── the workflow defines no tools ─────────────────────────────────────────────

# The reviewed node list. Every one of these reads or writes the pipeline's own state; none acts on the world.
ALLOWED_GRAPH_NODES = {
    "plan", "spellcheck", "rewrite", "plan_retrieval", "retrieve", "rerank", "assess_evidence", "generate",
    "build_evidence", "answer_planning", "extract_claims", "verify_claims", "repair_answer", "align_citations",
    "evaluate", "gate", "finalize_allow", "finalize_fallback", "finalize_abstain", "finalize_insufficient",
}


def test_the_langgraph_workflow_is_a_fixed_pipeline_with_no_tool_nodes():
    pytest.importorskip("langgraph")
    from app.services.workflow import graph as graph_module

    source = inspect.getsource(graph_module.build_workflow_graph)
    added = set(__import__("re").findall(r'add_node\(\s*"([a-z_]+)"', source))
    assert added, "could not read the workflow's nodes"
    unknown = added - ALLOWED_GRAPH_NODES
    assert not unknown, f"New workflow node(s) {sorted(unknown)}: if one acts on the world it needs the tool controls described in docs/GUARDRAILS.md."
    assert not [n for n in added if any(w in n for w in ("tool", "shell", "exec", "browse", "fetch", "sql", "file"))]


def test_the_workflow_loop_counts_are_capped_whatever_the_settings_say():
    from types import SimpleNamespace
    from app.services.workflow.workflow_service import MAX_GRAPH_LOOPS, MAX_REPAIR_PASSES, recursion_limit_for

    huge = SimpleNamespace(max_retry_loops=10_000, max_repair_attempts=10_000)
    assert recursion_limit_for(huge) <= (MAX_GRAPH_LOOPS + 1) * (MAX_REPAIR_PASSES + 1) * 15
    assert recursion_limit_for(SimpleNamespace(max_retry_loops=-5, max_repair_attempts=-1)) >= 15


# ── every route is authenticated unless it is deliberately public ──────────────

AUTH_DEPENDENCIES = {
    auth_deps.get_identity, auth_deps.get_current_user, auth_deps.get_current_user_optional,
    auth_deps.require_ops_access, auth_deps.require_admin, auth_deps.require_platform_admin,
    auth_deps.require_super_admin_user, auth_deps.require_self_or_admin,
}
# The sign-in surface itself, and probes that must answer without a credential.
PUBLIC_ROUTES = {
    ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"), ("POST", "/api/auth/refresh"),
    ("POST", "/api/auth/register"), ("GET", "/healthz"), ("GET", "/readyz"),
}


def _dependency_callables(dependant):
    yield dependant.call
    for sub in dependant.dependencies:
        yield from _dependency_callables(sub)


def test_every_api_route_is_authenticated_or_deliberately_public():
    unprotected = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if set(_dependency_callables(route.dependant)) & AUTH_DEPENDENCIES:
            continue
        for method in route.methods - {"HEAD", "OPTIONS"}:
            if (method, route.path) not in PUBLIC_ROUTES:
                unprotected.append(f"{method} {route.path}")
    assert not unprotected, "Route(s) with no authentication dependency:\n  " + "\n  ".join(sorted(unprotected))


def test_the_public_list_has_no_stale_entries():
    existing = {(m, r.path) for r in app.routes if isinstance(r, APIRoute) for m in r.methods}
    assert PUBLIC_ROUTES <= existing


def test_the_guardrail_admin_routes_are_all_present_and_protected():
    paths = {r.path for r in app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/guardrails")}
    assert paths == {
        "/api/guardrails/policy", "/api/guardrails/policy/tenants/{tenant_id}", "/api/guardrails/policy/global",
        "/api/guardrails/summary", "/api/guardrails/events", "/api/guardrails/events/{event_id}/review",
    }


def test_interactive_docs_are_not_exposed_in_production():
    """/docs, /redoc and /openapi.json list every route; in production they are switched off."""
    import os
    import subprocess
    import sys

    code = "from app.main import app; print(app.docs_url, app.redoc_url, app.openapi_url)"
    env = {**os.environ, "APP_ENV": "production", "ENVIRONMENT": "production", "TELEMETRY_DB_URL": "sqlite://"}
    out = subprocess.run([sys.executable, "-c", code], cwd=str(APP.parent), env=env, capture_output=True, text=True, timeout=120)
    assert out.stdout.strip().splitlines()[-1] == "None None None", out.stderr[-500:]
