// Follow-up suggestions are produced AFTER the answer (the stream closes at `done`), so the client asks
// for them separately. The backend answers {status: "pending" | "ready" | "skipped" | "failed",
// followups: [...]}; "pending" is retried with a growing delay, everything else ends the poll. A missing
// suggestion list is never an error the reader should see: suggestions are a nicety.
const DELAYS_MS = [1500, 2000, 3000, 4000, 5000, 6000, 8000, 10000]

export function pollFollowups(fetchFollowups, onResult, { delays = DELAYS_MS, shouldStop = () => false, sleep } = {}) {
  const wait = sleep || ((ms) => new Promise((r) => setTimeout(r, ms)))
  let cancelled = false
  ;(async () => {
    for (const ms of delays) {
      await wait(ms)
      if (cancelled || shouldStop()) return
      let res
      try {
        res = await fetchFollowups()
      } catch (err) {
        // 404 = unknown to this server (expired, or another worker): nothing will ever arrive.
        if (err?.response?.status === 404) return
        continue
      }
      if (res?.status && res.status !== 'pending') {
        if (res.status === 'ready' && Array.isArray(res.followups)) onResult(res.followups)
        return
      }
    }
  })()
  return () => { cancelled = true }
}
