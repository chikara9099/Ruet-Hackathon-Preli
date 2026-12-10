"""Prometheus metrics (served at /metrics; optional bearer/query token via NW_METRICS_TOKEN)."""
from __future__ import annotations

try:
    from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
    ENABLED = True
except Exception:  # noqa: BLE001  (metrics are optional: never break the service)
    ENABLED = False

_LAT = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 1.5, 2, 3, 4, 5, 6, 8)


class _Noop:
    def labels(self, *a, **k):
        return self

    def inc(self, *a, **k):
        pass

    def observe(self, *a, **k):
        pass

    def set(self, *a, **k):
        pass

    def set_function(self, *a, **k):
        pass


if ENABLED:
    REQUESTS = Counter("nw_requests_total", "POST /decide requests", ["type", "status"])
    LATENCY = Histogram("nw_decide_seconds", "End-to-end /decide latency (incl. ordering waits)", ["type"], buckets=_LAT)
    DECISIONS = Counter("nw_decisions_total", "Decisions on money events", ["decision", "reason"])
    ERRORS = Counter("nw_errors_total", "Error responses", ["code"])
    RULE_COMPILES = Counter("nw_rule_compiles_total", "Rule text compilations by source", ["src"])
    RULESET_SECONDS = Histogram("nw_ruleset_compile_seconds", "Time to compile a whole ruleset", buckets=_LAT)
    LLM_CALLS = Counter("nw_llm_calls_total", "OpenAI calls", ["model", "outcome"])
    LLM_SECONDS = Histogram("nw_llm_seconds", "OpenAI call latency", ["model"], buckets=_LAT)
    GAP_GIVEUPS = Counter("nw_gap_giveups_total", "Seqs given up after gap timeout")
    SESSIONS = Gauge("nw_sessions", "Sessions in memory")
    PENDING = Gauge("nw_pending_events", "Events buffered waiting for their turn")
else:
    REQUESTS = LATENCY = DECISIONS = ERRORS = RULE_COMPILES = RULESET_SECONDS = LLM_CALLS = LLM_SECONDS = \
        GAP_GIVEUPS = SESSIONS = PENDING = _Noop()


def render() -> tuple[bytes, str]:
    if not ENABLED:
        return b"# prometheus_client not installed\n", "text/plain"
    return generate_latest(), CONTENT_TYPE_LATEST
