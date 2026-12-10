"""FastAPI entrypoint. Run with ONE worker: all state lives in this process."""
from __future__ import annotations

import asyncio
import gc
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response

from . import jsonx, metrics
from .rules import llm
from .rules.keywords import EVENT_TYPES
from .sequencer import Engine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

engine = Engine()


@asynccontextmanager
async def lifespan(_app):
    # Long-lived objects created at import time never need GC scanning: fewer/shorter GC pauses (p99).
    gc.collect()
    gc.freeze()
    warm = asyncio.ensure_future(llm.warm_loop()) if llm.available() else None
    yield
    if warm:
        warm.cancel()


app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def _json(obj, status: int = 200) -> Response:
    return Response(jsonx.dumps(obj), status_code=status, media_type="application/json")


@app.get("/", response_class=PlainTextResponse)
async def root():
    return "Night Watch is running"


@app.get("/health")
async def health():
    return {"status": "ok"}


_METRICS_TOKEN = os.environ.get("NW_METRICS_TOKEN", "")


@app.get("/metrics")
async def prom_metrics(request: Request):
    if _METRICS_TOKEN:
        auth = request.headers.get("authorization", "")
        if request.query_params.get("token") != _METRICS_TOKEN and auth != f"Bearer {_METRICS_TOKEN}":
            return PlainTextResponse("forbidden", status_code=403)
    metrics.SESSIONS.set(len(engine.sessions))
    metrics.PENDING.set(sum(len(s.pending) for s in engine.sessions.values()))
    data, ctype = metrics.render()
    return Response(data, media_type=ctype)


def _observe(typ: str, status: int, resp: dict, t0: float) -> None:
    try:
        metrics.REQUESTS.labels(typ, str(status)).inc()
        metrics.LATENCY.labels(typ).observe(time.perf_counter() - t0)
        if "error" in resp:
            metrics.ERRORS.labels(resp["error"]).inc()
        elif resp.get("decision") in ("APPROVE", "HOLD", "DECLINE"):
            metrics.DECISIONS.labels(resp["decision"], (resp.get("reason_codes") or ["NONE"])[0]).inc()
    except Exception:  # noqa: BLE001
        pass


@app.post("/decide")
async def decide(request: Request):
    t0 = time.perf_counter()
    raw = await request.body()
    try:
        body = jsonx.loads(raw)
    except Exception:  # noqa: BLE001
        body = None
    if not isinstance(body, dict):
        resp = {"error": "MALFORMED_JSON"}
        _observe("?", 400, resp, t0)
        return _json(resp, 400)
    status, resp = await engine.handle(body)
    typ = body.get("type") if isinstance(body.get("type"), str) and body.get("type") in EVENT_TYPES else "?"
    _observe(typ, status, resp, t0)
    return _json(resp, status)
