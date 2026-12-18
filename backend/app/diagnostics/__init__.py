"""RAG pipeline troubleshooting & diagnostic framework.

Layers (each depends only on the ones above it):

    stages     the stage catalogue + StageRecord                      (pure data)
    derive     Trace + model-call ledger -> StageRecords              (pure function)
    recorder   hand a derived trace to the telemetry writer           (request thread, non-blocking)
    store      idempotent persistence + request-completion stamping   (writer thread)
    queries    tenant-confined read models: percentiles, rates, ...   (API)
    analyzer   deterministic rules over those read models -> Findings (API)
    quality    gold-labelled benchmark / ingestion / live-trace checks
    regression threshold + minimum-sample regression detection, alerts
"""
