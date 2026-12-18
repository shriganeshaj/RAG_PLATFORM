"""The observability service owns the in-flight traces, so it must be ONE object
per process even when the first requests arrive together."""
from __future__ import annotations

import threading
import time

import app.services.observability.observability_service as obs


def test_concurrent_first_calls_share_one_service(monkeypatch):
    monkeypatch.setattr(obs, "_observability_service", None)
    # Widen the construction window so an unlocked check-then-set would race.
    monkeypatch.setattr(obs, "_build_langfuse_client", lambda settings: time.sleep(0.15))

    found, gate = [], threading.Barrier(4)

    def grab():
        gate.wait()
        found.append(obs.get_observability_service())

    threads = [threading.Thread(target=grab) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(found) == 4 and len({id(s) for s in found}) == 1
