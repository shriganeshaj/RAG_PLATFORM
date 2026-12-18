"""Cross-worker concurrency limits for model calls (Redis leases).

`llm_governor.LLMGovernor` limits are per PROCESS. Run four uvicorn workers and the endpoint is allowed
four times the provider budget, four times the background cap, four times the per-purpose limit: the
protection quietly scales away exactly when the deployment scales out. An in-process semaphore is not a
distributed limit.

This module enforces the SAME numbers across every worker that shares a Redis:

* a slot is a LEASE: one member of a sorted set whose score is its expiry (ms, Redis clock). A worker that
  crashes mid-call cannot leak capacity forever; its lease just expires (`ttl` = the call's own deadline
  plus a margin, never longer than `max_lease_s`).
* acquisition is ONE Lua script over every key the call is counted against (provider total, background
  class, purpose, tenant). Redis runs a script to completion, so the check-and-take is atomic: two workers
  can never both take the last slot, and a call that fails one limit takes none of the others.
* tenant fairness is WORK-CONSERVING: a tenant is capped at `tenant_cap` slots of a purpose only while
  another tenant is active on that purpose (holding a lease or having asked within `contend_s`). A lone
  tenant may use the whole budget.

Redis unavailable -> `acquire` returns a "degraded" lease and the call proceeds under the PROCESS limits
alone (availability over strictness), which is counted (`degraded`) so it is visible, not silent.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass
from typing import Optional

from app.core import redis_client
from app.core.logger import get_logger

logger = get_logger(__name__)

# KEYS: 1..n counted sets, then (n+1) = tenants-seen set, (n+2) = tenant's own set
# ARGV: lease_id, ttl_ms, contend_ms, n, limit_1..limit_n, tenant_name, tenant_cap
# Returns 0 on success, else the 1-based index of the limit that refused (n+1 = tenant fairness).
_LUA = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local lease, ttl, contend, n = ARGV[1], tonumber(ARGV[2]), tonumber(ARGV[3]), tonumber(ARGV[4])
for i = 1, n do
  redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', now)
  local limit = tonumber(ARGV[4 + i])
  if limit > 0 and redis.call('ZCARD', KEYS[i]) >= limit then return i end
end
local seen, mine = KEYS[n + 1], KEYS[n + 2]
local tenant, tcap = ARGV[5 + n], tonumber(ARGV[6 + n])
if tenant ~= '' then
  redis.call('ZREMRANGEBYSCORE', seen, '-inf', now)
  redis.call('ZREMRANGEBYSCORE', mine, '-inf', now)
  redis.call('ZADD', seen, now + contend, tenant)
  if tcap > 0 and redis.call('ZCARD', mine) >= tcap then
    -- over its share: refuse only if some OTHER tenant is active (work-conserving)
    local active = redis.call('ZRANGEBYSCORE', seen, now, '+inf')
    for _, name in ipairs(active) do
      if name ~= tenant then return n + 1 end
    end
  end
end
for i = 1, n do
  redis.call('ZADD', KEYS[i], now + ttl, lease)
  redis.call('PEXPIRE', KEYS[i], ttl * 2)
end
if tenant ~= '' then
  redis.call('ZADD', mine, now + ttl, lease)
  redis.call('PEXPIRE', mine, ttl * 2)
  redis.call('PEXPIRE', seen, contend * 2)
end
return 0
"""


# KEYS: the lease's sets. ARGV: lease_id, ttl_ms. Extends only leases that still exist (never resurrects one
# that expired or was released), using Redis's clock like the acquire script.
_RENEW_LUA = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local ttl = tonumber(ARGV[2])
local renewed = 0
for i = 1, #KEYS do
  if redis.call('ZSCORE', KEYS[i], ARGV[1]) then
    redis.call('ZADD', KEYS[i], 'XX', now + ttl, ARGV[1])
    redis.call('PEXPIRE', KEYS[i], ttl * 2)
    renewed = renewed + 1
  end
end
return renewed
"""


@dataclass
class Lease:
    id: str
    keys: list[str]
    mine: str = ""
    degraded: bool = False          # Redis was unavailable: process limits only
    ttl_s: float = 30.0
    acquired_at: float = 0.0
    next_renew: float = 0.0


class GlobalSlots:
    def __init__(self) -> None:
        self._script = None
        self._script_client = None
        self._renew_script = None
        self.degraded = 0
        self.refused: dict[str, int] = {}
        self.renewed = 0
        self.expired_in_flight = 0
        # Leases this process holds, renewed by one daemon thread while their calls are in flight. A lease is
        # SHORT (llm_lease_ttl_s) so that a worker that dies frees its slots within about that long; a worker
        # that is alive keeps renewing, so a long streamed answer is never cut off by its own lease.
        self._held: dict[str, Lease] = {}
        self._held_lock = threading.Lock()
        self._renewer: Optional[threading.Thread] = None

    def enabled(self, settings=None) -> bool:
        from app.core.config import get_settings

        s = settings or get_settings()
        mode = str(getattr(s, "llm_global_limits", "auto") or "auto").lower()
        if mode == "off":
            return False
        return bool(getattr(s, "redis_url", "") or "")          # auto/on both need a Redis to exist

    def _get_script(self, client):
        if self._script is None or self._script_client is not client:
            self._script = client.register_script(_LUA)
            self._script_client = client
        return self._script

    @staticmethod
    def _k(*parts: str) -> str:
        return redis_client.key("llm", "slots", *parts)

    def try_acquire(
        self, *, provider: str, purpose: str, is_background: bool, tenant: Optional[str],
        provider_limit: int, background_limit: int, purpose_limit: int, tenant_cap: int,
        ttl_s: float, contend_s: float = 10.0,
    ) -> tuple[Optional[Lease], Optional[str]]:
        """(lease, None) when admitted; (None, "<limit name>") when refused; (degraded lease, None) when
        Redis is not reachable."""
        lease_id = uuid.uuid4().hex
        pkey = self._k(provider)
        keys = [pkey + ":total"]
        limits = [provider_limit]
        names = ["provider_total"]
        if is_background:
            keys.append(pkey + ":background")
            limits.append(background_limit)
            names.append("background_cap")
        keys.append(pkey + ":p:" + purpose)
        limits.append(purpose_limit)
        names.append("purpose_limit")
        n = len(keys)
        tenant_name = tenant or ""
        seen = pkey + ":tenants:" + purpose
        mine = pkey + ":t:" + purpose + ":" + tenant_name if tenant_name else pkey + ":t:" + purpose + ":-"
        args = [lease_id, int(ttl_s * 1000), int(contend_s * 1000), n, *limits, tenant_name, tenant_cap]

        def run(client):
            return int(self._get_script(client)(keys=[*keys, seen, mine], args=args))

        verdict = redis_client.safely(run, default=None)
        if verdict is None:
            self.degraded += 1
            return Lease(lease_id, [], "", degraded=True), None
        if verdict == 0:
            lease = Lease(lease_id, keys, mine if tenant_name else "", ttl_s=ttl_s, acquired_at=time.monotonic())
            lease.next_renew = lease.acquired_at + max(0.25, ttl_s / 3.0)
            self._track(lease)
            return lease, None
        name = names[verdict - 1] if verdict <= n else "tenant_fairness"
        self.refused[name] = self.refused.get(name, 0) + 1
        return None, name

    def _track(self, lease: Lease) -> None:
        with self._held_lock:
            self._held[lease.id] = lease
            if self._renewer is None or not self._renewer.is_alive():
                self._renewer = threading.Thread(target=self._renew_loop, name="llm-lease-renewer", daemon=True)
                self._renewer.start()

    def _renew_loop(self) -> None:
        """Wake often, renew each lease when ITS third-of-ttl is due. (An earlier version slept for a time
        computed from the leases it held when the loop started, so a lease acquired during a long sleep could
        lapse before the next wake-up.)"""
        idle_since = None
        while True:
            now = time.monotonic()
            with self._held_lock:
                leases = list(self._held.values())
                if not leases:
                    idle_since = idle_since or now
                    if now - idle_since > 1.0:
                        self._renewer = None
                        return
                else:
                    idle_since = None
            for lease in leases:
                if lease.next_renew > now:
                    continue
                with self._held_lock:
                    if lease.id not in self._held:
                        continue
                lease.next_renew = now + max(0.25, lease.ttl_s / 3.0)
                keys = [*lease.keys, *([lease.mine] if lease.mine else [])]

                def run(client, lease=lease, keys=keys):
                    # Registered on THIS client every time (building the Script object is a hash, not a
                    # network call). A cached script bound to a replaced client raised, `safely` then marked
                    # Redis down, and renewals silently stopped.
                    script = client.register_script(_RENEW_LUA)
                    return int(script(keys=keys, args=[lease.id, int(lease.ttl_s * 1000)]))

                result = redis_client.safely(run, default=None)
                if result is None:
                    continue                        # Redis down: nothing to extend; process limits still apply
                if result == 0:
                    self.expired_in_flight += 1     # the lease lapsed while the call was still running
                else:
                    self.renewed += 1
            time.sleep(0.1)

    def release(self, lease: Lease) -> None:
        if lease is None:
            return
        with self._held_lock:
            self._held.pop(lease.id, None)
        if lease.degraded or not lease.keys:
            return

        def run(client):
            pipe = client.pipeline()
            for k in lease.keys:
                pipe.zrem(k, lease.id)
            if lease.mine:
                pipe.zrem(lease.mine, lease.id)
            pipe.execute()

        redis_client.safely(run)

    def snapshot(self) -> dict:
        with self._held_lock:
            held = len(self._held)
        return {"degraded_acquisitions": self.degraded, "refused": dict(self.refused),
                "leases_held_by_this_worker": held, "renewals": self.renewed,
                "leases_expired_while_running": self.expired_in_flight}


_SLOTS = GlobalSlots()


def get_global_slots() -> GlobalSlots:
    return _SLOTS
