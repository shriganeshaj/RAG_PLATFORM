/**
 * Milliseconds a trace span took, or null while it has not ended.
 *
 * Computed from the span's timestamps. The API does not send a `latency_ms` field (on the
 * server it is a Python property, which is not serialized), so anything that read
 * `span.latency_ms` showed nothing.
 */
export function spanMs(span) {
  if (!span || span.end_ts == null || span.start_ts == null) return null
  return Math.max(0, Math.round((span.end_ts - span.start_ts) * 1000 * 100) / 100)
}
