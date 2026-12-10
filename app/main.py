"""FastAPI entrypoint. Run with ONE worker: all state lives in this process."""
from __future__ import annotations

import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .sequencer import Engine

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None)
engine = Engine()


def _reject_constant(x):
    raise ValueError(f"invalid JSON constant {x}")


@app.get("/", response_class=PlainTextResponse)
async def root():
    return "Night Watch is running"


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
    status, resp = await engine.handle(body)
    return JSONResponse(resp, status_code=status)
