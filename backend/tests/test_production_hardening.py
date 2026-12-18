"""Regression tests for the production-readiness pass (unit level): ingestion
resource ceilings, restart recovery, the shared rate limiter, secret/TLS guards and
error scrubbing. Each pins a defect reproduced before it was fixed."""
import io
import json
import time
import zipfile
from types import SimpleNamespace

import pytest

from app.core import rate_limit, redis_client
from app.core.config import Settings
from app.core.hardening import production_problems, production_warnings
from app.models.schemas import DocumentStatus
from app.services.ingestion import limits
from app.services.ingestion.limits import IngestionLimitError, public_error


def cfg(**kw):
    return SimpleNamespace(**kw)


# ─── Ingestion ceilings ──────────────────────────────────────────────────────

def test_a_huge_text_file_is_refused_before_it_is_read(tmp_path):
    f = tmp_path / "big.txt"
    f.write_bytes(b"a" * (3 * 1024 * 1024))
    with pytest.raises(IngestionLimitError, match="limit is 2 MB"):
        limits.guard_text_file(str(f), cfg(max_text_file_mb=2))
    limits.guard_text_file(str(f), cfg(max_text_file_mb=0))  # 0 = unlimited


def test_a_zip_bomb_is_refused_by_its_declared_size(tmp_path):
    f = tmp_path / "bomb.docx"
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"0" * (50 * 1024 * 1024))   # 50 MB of zeros ~ 50 KB on disk
    assert f.stat().st_size < 1024 * 1024
    with pytest.raises(IngestionLimitError, match="expand"):
        limits.guard_zip_container(str(f), cfg(max_zip_uncompressed_mb=10, max_zip_members=100))
    limits.guard_zip_container(str(f), cfg(max_zip_uncompressed_mb=100, max_zip_members=100))


def test_a_zip_with_too_many_parts_is_refused(tmp_path):
    f = tmp_path / "many.xlsx"
    with zipfile.ZipFile(f, "w") as z:
        for i in range(30):
            z.writestr(f"p{i}.xml", b"x")
    with pytest.raises(IngestionLimitError, match="internal parts"):
        limits.guard_zip_container(str(f), cfg(max_zip_uncompressed_mb=100, max_zip_members=10))


def test_a_file_that_is_not_a_zip_is_left_for_its_own_parser_to_report(tmp_path):
    f = tmp_path / "x.docx"
    f.write_bytes(b"not a zip")
    limits.guard_zip_container(str(f), cfg(max_zip_uncompressed_mb=1, max_zip_members=1))


def test_image_dimensions_over_the_pixel_ceiling_are_refused():
    with pytest.raises(IngestionLimitError, match="24000x24000"):
        limits.guard_image_dimensions(24000, 24000, cfg(max_image_pixels=100_000_000))
    limits.guard_image_dimensions(4000, 3000, cfg(max_image_pixels=100_000_000))


def test_a_decompression_bomb_png_is_not_decoded(monkeypatch):
    """A tiny PNG declaring 169 MP. Pillow only WARNS between 1x and 2x its threshold, so
    with the old 300 MP setting anything up to 600 MP decoded fully (several GB once
    converted). Now the ceiling is 100 MP and the header is checked before decoding."""
    PIL = pytest.importorskip("PIL.Image")
    from app.services.ingestion import image_utils

    buf = io.BytesIO()
    PIL.new("1", (1, 1)).save(buf, format="PNG")
    # Rewrite the IHDR to declare 25000x25000 (the pixel data is not what is checked).
    import struct, zlib

    raw = bytearray(buf.getvalue())
    ihdr_at = raw.index(b"IHDR") + 4
    raw[ihdr_at:ihdr_at + 8] = struct.pack(">II", 13000, 13000)
    crc = zlib.crc32(bytes(raw[ihdr_at - 4:ihdr_at + 13])) & 0xFFFFFFFF
    raw[ihdr_at + 13:ihdr_at + 17] = struct.pack(">I", crc)
    assert PIL.open(io.BytesIO(bytes(raw))).size == (13000, 13000)   # the header really declares 169 MP

    def must_not_decode(self, *a, **k):
        raise AssertionError("pixels were decoded for an image over the ceiling")

    monkeypatch.setattr(PIL.Image, "load", must_not_decode)
    assert image_utils.normalize_image(bytes(raw)) is None


def test_pdf_page_count_ceiling():
    with pytest.raises(IngestionLimitError, match="5000 pages"):
        limits.guard_pdf_pages(5000, cfg(max_pdf_pages=3000))
    limits.guard_pdf_pages(428, cfg(max_pdf_pages=3000))


def test_render_dpi_is_reduced_for_an_enormous_page_and_unchanged_for_a_normal_one():
    s = cfg(max_image_pixels=100_000_000)
    assert limits.render_dpi_for(612, 792, 150, s) == 150            # US Letter
    assert limits.render_dpi_for(2384, 3370, 150, s) == 150          # A0 poster
    reduced = limits.render_dpi_for(14400, 14400, 150, s)            # PDF max page: 200 inches square
    assert reduced is not None and reduced < 150
    assert 14400 / 72 * reduced * (14400 / 72 * reduced) <= 100_000_000
    assert limits.render_dpi_for(5_000_000, 5_000_000, 150, s) is None   # not renderable at any sane DPI


def test_the_parsed_text_ceiling():
    node = SimpleNamespace(text="x" * 600, table_rows=None)
    doc = SimpleNamespace(nodes=[node, node])
    with pytest.raises(IngestionLimitError, match="characters"):
        limits.enforce_parsed_limits(doc, cfg(max_document_chars=1000))
    limits.enforce_parsed_limits(doc, cfg(max_document_chars=5000))


def test_csv_parsing_keeps_only_the_first_rows_without_materialising_the_rest(tmp_path):
    from app.services.ingestion.parsers import parse_csv_structured

    f = tmp_path / "big.csv"
    with open(f, "w", encoding="utf-8", newline="") as fh:
        fh.write("id,name,amount\n")
        for i in range(60000):
            fh.write(f"{i},item {i},{i * 3}\n")
    doc = parse_csv_structured(str(f), cfg(max_text_file_mb=32))
    assert len(doc.nodes) == 1
    assert len(doc.nodes[0].table_rows) == 2000
    assert doc.nodes[0].table_rows[0] == ["id", "name", "amount"]


def test_csv_over_the_size_cap_is_refused(tmp_path):
    from app.services.ingestion.parsers import parse_csv_structured

    f = tmp_path / "huge.csv"
    f.write_bytes(b"a,b\n" + b"1,2\n" * (1024 * 1024))
    with pytest.raises(IngestionLimitError):
        parse_csv_structured(str(f), cfg(max_text_file_mb=1))


def test_a_pdf_over_the_page_limit_fails_with_a_clear_message_not_a_silent_fallback(tmp_path):
    pypdf = pytest.importorskip("pypdf")
    from app.services.ingestion.parsers import parse_pdf_structured

    w = pypdf.PdfWriter()
    for _ in range(6):
        w.add_blank_page(width=200, height=200)
    f = tmp_path / "six.pdf"
    with open(f, "wb") as fh:
        w.write(fh)
    settings = Settings(_env_file=None, max_pdf_pages=3)
    with pytest.raises(IngestionLimitError, match="6 pages"):
        parse_pdf_structured(str(f), settings)


# ─── Errors shown to users are scrubbed ───────────────────────────────────────

def test_public_error_hides_urls_paths_and_keys():
    import httpx

    exc = httpx.ConnectError("All connection attempts failed for https://chatops.mkcl.org/gemma/v1/chat/completions")
    msg = public_error(exc)
    assert "chatops.mkcl.org" not in msg and "ConnectError" in msg
    assert "D:\\secret\\dir" not in public_error(OSError(2, "No such file", "D:\\secret\\dir\\file.pdf"))
    assert "sk-abcdefghijklmnopqrstuvwx" not in public_error(RuntimeError("bad key sk-abcdefghijklmnopqrstuvwx"))
    assert "/srv/app/data" not in public_error(FileNotFoundError("/srv/app/data/uploads/doc.pdf"))


def test_public_error_keeps_our_own_limit_messages_verbatim():
    assert public_error(IngestionLimitError("PDF has 5000 pages; the limit is 3000.")) == "PDF has 5000 pages; the limit is 3000."


def test_public_error_is_bounded():
    assert len(public_error(RuntimeError("x" * 5000))) <= 240


# ─── Recovery of interrupted ingestions ───────────────────────────────────────

def _store(docs, updates):
    return SimpleNamespace(
        list_processing_documents=lambda: docs,
        update_document_status=lambda doc_id, status, **kw: updates.append((doc_id, status, kw.get("error"))),
    )


def test_a_redis_record_that_says_running_but_whose_owner_is_dead_is_recovered(monkeypatch):
    """The reported defect: recovery trusted the record alone, so a restart within the
    stall window left the document 'processing' forever."""
    from app.services.ingestion import recovery
    from app.services.progress import ProgressTracker, get_progress_tracker

    updates = []
    docs = [SimpleNamespace(id="doc_dead_owner", filename="a.pdf", created_at=0)]
    monkeypatch.setattr(ProgressTracker, "_remote_job", staticmethod(
        lambda job_id: {"status": "running", "owner_instance": "dead-process"}))
    monkeypatch.setattr(redis_client, "instance_alive", lambda i: False)
    assert recovery.recover_interrupted_ingestions(_store(docs, updates)) == 1
    assert updates[0][0] == "doc_dead_owner" and updates[0][1] == DocumentStatus.FAILED


def test_a_job_owned_by_a_live_sibling_is_left_alone(monkeypatch):
    from app.services.ingestion import recovery
    from app.services.progress import ProgressTracker

    updates = []
    docs = [SimpleNamespace(id="doc_sibling", filename="b.pdf", created_at=0)]
    monkeypatch.setattr(ProgressTracker, "_remote_job", staticmethod(
        lambda job_id: {"status": "running", "owner_instance": "sibling"}))
    monkeypatch.setattr(redis_client, "instance_alive", lambda i: i == "sibling")
    assert recovery.recover_interrupted_ingestions(_store(docs, updates)) == 0
    assert updates == []


def test_a_job_this_process_is_running_is_never_recovered(monkeypatch):
    from app.services.ingestion import recovery
    from app.services.progress import ProgressTracker, get_progress_tracker

    tracker = get_progress_tracker()
    tracker.start("doc_mine", "ingestion", "mine.pdf", stage="parsing")
    try:
        monkeypatch.setattr(ProgressTracker, "_remote_job", staticmethod(lambda job_id: None))
        updates = []
        docs = [SimpleNamespace(id="doc_mine", filename="mine.pdf", created_at=0)]
        assert recovery.recover_interrupted_ingestions(_store(docs, updates)) == 0
    finally:
        tracker.finish("doc_mine", "done")


def test_a_periodic_sweep_ignores_documents_uploaded_a_moment_ago(monkeypatch):
    from app.services.ingestion import recovery
    from app.services.progress import ProgressTracker

    monkeypatch.setattr(ProgressTracker, "_remote_job", staticmethod(lambda job_id: None))
    updates = []
    docs = [SimpleNamespace(id="doc_new", filename="n.pdf", created_at=time.time()),
            SimpleNamespace(id="doc_old", filename="o.pdf", created_at=time.time() - 3600)]
    assert recovery.recover_interrupted_ingestions(_store(docs, updates), min_age_seconds=300) == 1
    assert [u[0] for u in updates] == ["doc_old"]


def test_pending_traces_are_finalized_as_interrupted_at_startup(tmp_path):
    from app.db.metadata_store import MetadataStore
    from app.models.schemas import ExecutionMode, Trace

    store = MetadataStore(str(tmp_path / "m.db"))
    store.upsert_trace(Trace(trace_id="t_pending", query="[summarize] x", collection_id="c", mode=ExecutionMode.ASYNC))
    store.upsert_trace(Trace(trace_id="t_done", query="q", collection_id="c", mode=ExecutionMode.SYNC,
                             answer="fine", blocked=False))
    assert store.fail_pending_traces("interrupted") == 1
    assert store.get_trace("t_pending").answer == "interrupted" and store.get_trace("t_pending").blocked is True
    assert store.get_trace("t_done").answer == "fine"


# ─── Rate limiting ───────────────────────────────────────────────────────────

def test_local_limiter_forgets_idle_keys_instead_of_growing_forever():
    rl = rate_limit.RateLimiter(max_requests=1, window_seconds=1.0)
    for i in range(3000):
        rl.allow(f"spoofed-ip-{i}", now=100.0)
    rl.allow("later", now=500.0)
    for i in range(rate_limit._SWEEP_EVERY):
        rl.allow("later", now=500.0)
    assert len(rl._hits) < 50, len(rl._hits)


def test_shared_window_limiter_falls_back_to_the_process_without_redis():
    lim = rate_limit.SharedWindowLimiter("t", limit=3, window_seconds=60)
    assert [lim.hit("k")[0] for _ in range(5)] == [True, True, True, False, False]
    assert lim.hit("k")[1] >= 1
    assert lim.hit("other")[0] is True


class _FakeRedisClient:
    """INCRBY/EXPIRE with the semantics of the real thing, shared by two 'workers'."""

    def __init__(self):
        self.data, self.ttl = {}, {}

    def incrby(self, key, n):
        self.data[key] = self.data.get(key, 0) + n
        return self.data[key]

    def expire(self, key, seconds):
        self.ttl[key] = seconds

    def pipeline(self, transaction=False):
        outer = self

        class Pipe:
            def __init__(self):
                self.ops = []

            def incrby(self, key, n):
                self.ops.append(lambda: outer.incrby(key, n))

            def expire(self, key, seconds):
                self.ops.append(lambda: outer.expire(key, seconds))

            def execute(self):
                return [op() for op in self.ops]

        return Pipe()


def test_two_workers_share_one_limit_through_redis(monkeypatch):
    shared = _FakeRedisClient()
    monkeypatch.setattr(redis_client, "safely", lambda fn, default=None: fn(shared))
    monkeypatch.setattr(redis_client, "key", lambda *parts: ":".join(parts))
    worker_a = rate_limit.SharedWindowLimiter("ip", limit=4, window_seconds=60)
    worker_b = rate_limit.SharedWindowLimiter("ip", limit=4, window_seconds=60)   # a second process
    results = [worker_a.hit("1.2.3.4")[0], worker_b.hit("1.2.3.4")[0],
               worker_a.hit("1.2.3.4")[0], worker_b.hit("1.2.3.4")[0],
               worker_a.hit("1.2.3.4")[0], worker_b.hit("1.2.3.4")[0]]
    assert results == [True, True, True, True, False, False], "N workers must NOT mean N times the limit"
    assert all(ttl >= 60 for ttl in shared.ttl.values()), "counters must expire"


def test_redis_down_degrades_to_the_local_window_not_to_no_limit(monkeypatch):
    monkeypatch.setattr(redis_client, "safely", lambda fn, default=None: default)   # Redis unreachable
    lim = rate_limit.SharedWindowLimiter("ip", limit=2, window_seconds=60)
    assert [lim.hit("x")[0] for _ in range(4)] == [True, True, False, False]


def test_quota_applies_to_signed_in_users_only():
    rate_limit.reset_for_tests()
    s = cfg(quota_chat_per_minute=2)
    open_mode = SimpleNamespace(user_id=None)
    for _ in range(10):
        rate_limit.check_quota(open_mode, "chat", settings=s)   # no users to apportion between
    user = SimpleNamespace(user_id="u1")
    rate_limit.check_quota(user, "chat", settings=s)
    rate_limit.check_quota(user, "chat", settings=s)
    with pytest.raises(Exception) as ei:
        rate_limit.check_quota(user, "chat", settings=s)
    assert getattr(ei.value, "status_code", None) == 429 and "Retry-After" in ei.value.headers
    rate_limit.check_quota(SimpleNamespace(user_id="u2"), "chat", settings=s)   # someone else is fine
    rate_limit.reset_for_tests()


def test_middleware_limits_per_ip_but_never_the_probes():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.add_middleware(rate_limit.RateLimitMiddleware, max_requests=2, window_seconds=60.0)

    @app.get("/x")
    def x():
        return {}

    @app.get("/healthz")
    def h():
        return {}

    c = TestClient(app)
    assert [c.get("/x").status_code for _ in range(3)] == [200, 200, 429]
    assert c.get("/x").headers["retry-after"]
    assert all(c.get("/healthz").status_code == 200 for _ in range(10))


def test_ingestion_queue_refuses_when_too_many_documents_wait(monkeypatch):
    from fastapi import HTTPException
    from app.services.ingestion import ingestion_queue

    class Pool:
        _work_queue = SimpleNamespace(qsize=lambda: 199)

    monkeypatch.setattr(ingestion_queue, "_get_executor", lambda: Pool())
    monkeypatch.setattr(ingestion_queue, "get_settings", lambda: cfg(max_queued_ingestions=200))
    ingestion_queue.ensure_ingestion_capacity(1)
    with pytest.raises(HTTPException) as ei:
        ingestion_queue.ensure_ingestion_capacity(2)
    assert ei.value.status_code == 429


# ─── Secrets, TLS and the production guard ────────────────────────────────────

def test_tls_verification_is_on_by_default():
    s = Settings(_env_file=None)
    assert s.llm_verify_ssl is True
    assert s.llm_tls_verify is True and s.embedding_tls_verify is True


def _prod(**kw):
    base = dict(
        _env_file=None, app_env="production", jwt_secret="Xk9-" + "q7Lm2PzR8vTn4Bw6" * 3, rbac_enabled=True,
        auth_enabled=True, registration_enabled=False, cors_origins="https://rag.example.org",
    )
    base.update(kw)
    return Settings(**base)


def test_production_refuses_unverified_tls():
    problems = " ".join(production_problems(_prod(llm_verify_ssl=False)))
    assert "LLM_VERIFY_SSL" in problems
    assert production_problems(_prod(llm_verify_ssl=False, llm_ca_bundle="/etc/ssl/internal-ca.pem")) == []


def test_the_anthropic_provider_is_not_blamed_for_the_openai_compatible_tls_switch():
    s = _prod(llm_provider="anthropic", llm_verify_ssl=False, embedding_provider="openai_compatible")
    assert not any("LLM_VERIFY_SSL" in p for p in production_problems(s))


def test_production_refuses_a_weak_admin_token_but_allows_none_or_a_strong_one():
    assert any("ANALYTICS_ADMIN_TOKEN" in p for p in production_problems(_prod(analytics_admin_token="admin")))
    assert any("ANALYTICS_ADMIN_TOKEN" in p for p in production_problems(_prod(analytics_admin_token="changeme" * 5)))
    assert production_problems(_prod(analytics_admin_token="")) == []
    assert production_problems(_prod(analytics_admin_token="V7s-" + "k2Qm9ZpL4xTn8Rw3" * 3)) == []


def test_production_warns_about_a_proxy_blind_and_single_process_only_setup():
    warnings = " ".join(production_warnings(_prod()))
    assert "TRUSTED_PROXIES" in warnings and "REDIS_URL" in warnings


def test_a_non_ascii_admin_token_header_is_a_refusal_not_a_server_error(monkeypatch):
    from app.auth import deps

    monkeypatch.setattr(deps, "get_settings", lambda: cfg(analytics_admin_token="correct-horse-battery-staple-0000"))
    assert deps._admin_token_matches("pr\u00e9sident") is False
    assert deps._admin_token_matches("correct-horse-battery-staple-0000") is True


def test_a_non_ascii_csrf_header_is_a_refusal_not_a_server_error():
    from app.auth.security import csrf_matches, csrf_token_for

    assert csrf_matches("\u00e9\u00e8", "sid", "secret-secret-secret") is False
    assert csrf_matches(csrf_token_for("sid", "secret-secret-secret"), "sid", "secret-secret-secret") is True


def test_redis_url_credentials_never_reach_the_log():
    assert redis_client.redact_url("redis://:hunter2@cache.internal:6379/0") == "redis://***@cache.internal:6379/0"
    assert redis_client.redact_url("redis://user:hunter2@cache.internal/0") == "redis://***@cache.internal/0"
    assert redis_client.redact_url("redis://127.0.0.1:6380/0") == "redis://127.0.0.1:6380/0"


def test_docs_endpoints_are_off_in_production():
    """/docs, /redoc and /openapi.json are not exposed in production.

    Checked in a SUBPROCESS. This used to clear the cached Settings and reload app.main inside the
    test process, which left every later test holding auth singletons built from a different Settings
    object than the one its fixtures patched: valid tokens answered 401 for the rest of the suite
    (the order-dependent failures in test_production_readiness / test_tenant_isolation)."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    code = "from app.main import app; print(app.docs_url, app.redoc_url, app.openapi_url)"
    env = {**os.environ, "APP_ENV": "production", "ENVIRONMENT": "production", "TELEMETRY_DB_URL": "sqlite://"}
    out = subprocess.run([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parents[1]), env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.stdout.strip().splitlines()[-1] == "None None None", out.stderr[-500:]


def test_a_chat_cancel_flag_expires_but_a_job_stop_flag_does_not(monkeypatch):
    from app.services import cancellation

    calls = []

    class R:
        def set(self, key, value, ex=None):
            calls.append((key, ex))

    monkeypatch.setattr(redis_client, "safely", lambda fn, default=None: fn(R()))
    monkeypatch.setattr(redis_client, "key", lambda *p: ":".join(p))
    cancellation.request_cancel("trace_1", ttl=cancellation.CHAT_STOP_TTL_SECONDS)
    cancellation.request_cancel("job_1")
    assert calls[0][1] and calls[0][1] > 0, "a chat cancel is never finished by anyone: it must expire"
    assert calls[1][1] is None, "a job's pending stop must not be evictable (existing design)"


def test_dead_owner_job_records_are_reaped(monkeypatch):
    from app.services.progress import ProgressTracker

    written = {}
    dead = {"job_id": "j1", "status": "running", "owner_instance": "gone", "updated_at": time.time()}
    live = {"job_id": "j2", "status": "running", "owner_instance": "alive", "updated_at": time.time()}
    mine = {"job_id": "j3", "status": "running", "owner_instance": redis_client.INSTANCE_ID, "updated_at": time.time()}
    monkeypatch.setattr(ProgressTracker, "_remote_jobs", classmethod(lambda cls: [dead, live, mine]))
    monkeypatch.setattr(redis_client, "instance_alive", lambda i: i == "alive")
    monkeypatch.setattr(redis_client, "key", lambda *p: ":".join(p))
    monkeypatch.setattr(redis_client, "safely", lambda fn, default=None: fn(SimpleNamespace(
        set=lambda k, v, ex=None: written.__setitem__(k, (json.loads(v), ex)))))
    assert ProgressTracker.reap_orphans() == 1
    record, ttl = written["progress:j1"]
    assert record["status"] == "failed" and ttl and ttl > 0


# ─── Pathological text must not stall ingestion (found by the live run) ───────
# A 100 KB file of one repeated character took 58 s to chunk and 80 s to prepare, and
# held a worker (and the API with it) while it did. Each bound is generous: the old
# code needed minutes, the fixed code needs well under a second.

def _slow(seconds, fn, *a, **k):
    t = time.time()
    out = fn(*a, **k)
    elapsed = time.time() - t
    assert elapsed < seconds, f"took {elapsed:.1f}s (limit {seconds}s)"
    return out


@pytest.mark.parametrize("unit", ["x", "-", ".", "_", " ", "\u00e9", "\u6f22"])
def test_counting_tokens_in_a_long_uniform_run_is_linear(unit):
    from app.core.tokens import count_tokens

    assert _slow(8, count_tokens, unit * 200_000) > 0


def test_windowed_token_counts_match_the_exact_count_on_real_text():
    from app.core.tokens import _get_encoding, count_tokens

    enc = _get_encoding()
    if enc is None:
        pytest.skip("tiktoken vocabulary unavailable offline")
    prose = ("Refunds are issued to the original payment method within 5 business days of approval. "
             "Enterprise contracts follow the terms of their own agreement. ") * 300
    exact = len(enc.encode(prose, disallowed_special=()))
    assert abs(count_tokens(prose) - exact) / exact < 0.01
    short = prose[:3000]
    assert count_tokens(short) == len(enc.encode(short, disallowed_special=()))   # short text is exact


@pytest.mark.parametrize("unit", ["x", "-", "ab-", "word-\n", "ABC DEF\n", "# H\n"])
def test_chunking_and_preparing_pathological_text_is_fast(tmp_path, unit):
    from app.core.config import get_settings
    from app.services.ingestion.chunker import chunk_text
    from app.services.ingestion.parsers import parse_txt_structured
    from app.services.ingestion.structure import prepare_document

    s = get_settings()
    text = (unit * (150_000 // len(unit) + 1))[:150_000]
    f = tmp_path / "p.txt"
    f.write_text(text, encoding="utf-8")
    doc = parse_txt_structured(str(f), s)
    _slow(10, prepare_document, doc, s)
    for strategy in ("recursive", "section"):
        _slow(12, chunk_text, text, s.chunk_size, s.chunk_overlap, strategy)


def test_dehyphenation_still_joins_ordinary_hyphenated_lines():
    from app.services.ingestion.structure import PrepStats, _Line, _dehyphenate

    lines = [_Line(1, "the administra-", 0, False), _Line(1, "tion approved it", 1, False)]
    out = _dehyphenate(lines, PrepStats())
    assert [ln.text for ln in out] == ["the administration approved it"]


def test_abandoned_in_flight_traces_are_reaped(tmp_path):
    from app.models.schemas import ExecutionMode
    from app.services.observability.observability_service import ObservabilityService

    # Constructing the service needs a full settings object; exercise the reaper on a bare instance.
    obj = ObservabilityService.__new__(ObservabilityService)
    import threading
    from app.models.schemas import Trace

    obj._lock = threading.Lock()
    obj._lf_roots, obj._lf_spans = {}, {}
    old = Trace(trace_id="old", query="q", collection_id="c", mode=ExecutionMode.SYNC)
    old.created_at = time.time() - 7200
    new = Trace(trace_id="new", query="q", collection_id="c", mode=ExecutionMode.SYNC)
    obj._active_traces = {"old": old, "new": new}
    with obj._lock:
        obj._reap_abandoned_locked()
    assert set(obj._active_traces) == {"new"}


def test_a_trickling_model_stream_is_cut_off_at_the_deadline(monkeypatch):
    from app.core import llm_providers

    class Resp:
        status_code = 200

        def iter_lines(self):
            while True:               # one frame at a time, forever
                yield 'data: {"choices":[{"delta":{"content":"x"}}]}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, *a, **k):
            return Resp()

    monkeypatch.setattr(llm_providers.httpx, "Client", Client)
    monkeypatch.setattr(llm_providers, "STREAM_MAX_SECONDS", 0.2)
    provider = llm_providers.OpenAICompatibleChatProvider("http://x", "k", "m")
    with pytest.raises(TimeoutError):
        for _ in provider.stream_chat([{"role": "user", "content": "hi"}], 0.1, 10, None):
            pass
