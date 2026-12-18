"""Locate and load the benchmark reports the existing harness writes.

Reuses the harness output as-is (`scripts/run_collection_benchmark.py` / `run_quality_eval.py` write
JSON with `overall`, `by_category`, `latency`, `versions` and one `rows` entry per question); nothing
here re-runs a benchmark. Report names are addressed as `<dir-key>/<file>`; the file part is matched
against a strict pattern and resolved inside a configured directory, so a name can never walk out of it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from app.core.config import get_settings
from app.diagnostics.config import get_diag_settings

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.json$")
_BACKEND = Path(__file__).resolve().parents[2]


def report_dirs() -> dict[str, Path]:
    cfg = get_diag_settings().report_dirs.strip()
    if cfg:
        out = {}
        for part in cfg.split(","):
            if "=" in part:
                key, path = part.split("=", 1)
                if re.fullmatch(r"[a-z0-9_-]{1,24}", key.strip()):
                    out[key.strip()] = Path(path.strip())
        return {k: v for k, v in out.items() if v.is_dir()}
    quality = getattr(get_settings(), "benchmark_report_dir", "") or ""
    candidates = {
        "quality": Path(quality) if quality else _BACKEND / "benchmarks" / "quality" / "results",
        "collection": _BACKEND / "benchmarks" / "ai_collection" / "results",
    }
    return {k: v for k, v in candidates.items() if v.is_dir()}


def _resolve(name: str) -> Optional[Path]:
    key, _, fname = name.partition("/")
    base = report_dirs().get(key)
    if base is None or not _NAME.match(fname):
        return None
    directory = base.resolve()
    path = (directory / fname).resolve()
    return path if path.parent == directory and path.is_file() else None


def load_report(name: str) -> Optional[dict[str, Any]]:
    """A report with per-question rows and aggregates, or None (missing / malformed / not a report)."""
    path = _resolve(name)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list) or not isinstance(data.get("overall"), dict):
        return None
    return data


def list_reports(limit: int = 60) -> list[dict]:
    out = []
    for key, base in report_dirs().items():
        for path in base.glob("*.json"):
            if not _NAME.match(path.name):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or not isinstance(data.get("rows"), list) or not isinstance(data.get("overall"), dict):
                continue
            overall = data["overall"]
            out.append({
                "name": f"{key}/{path.name}", "label": str(data.get("label") or path.stem)[:80],
                "profile": data.get("profile"), "finished_at": data.get("finished_at"),
                "mtime": path.stat().st_mtime, "questions": overall.get("n"),
                "errors": data.get("n_errors"),
                "answer_accuracy": overall.get("answer_accuracy"),
                "answer_fact_recall": overall.get("answer_fact_recall"),
                "cand_recall": overall.get("cand_recall"), "rerank_ndcg": overall.get("rerank_ndcg"),
            })
    out.sort(key=lambda r: r["mtime"], reverse=True)
    return out[:limit]


def load_strategy_report(key: str = "collection") -> Optional[dict]:
    """`retrieval_strategies.json`: dense / sparse / hybrid retrieval metrics per k, written by
    scripts/run_collection_retrieval.py. Aggregates only (no per-question rows)."""
    base = report_dirs().get(key)
    if base is None:
        return None
    path = base / "retrieval_strategies.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("strategies"), dict) else None
