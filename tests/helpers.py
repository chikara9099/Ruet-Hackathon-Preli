"""Test helpers: replay a night file (Night_Watch_Night_0.json format) against the ASGI app."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

FIXTURES = Path(__file__).parent / "fixtures"


def load_night(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def group_deliveries(night: dict) -> list[list[dict]]:
    """Consecutive deliveries of the same ooo block are sent concurrently."""
    groups: list[list[dict]] = []
    for d in night["deliveries"]:
        if d.get("wave") == "ooo" and groups and groups[-1][0].get("wave") == "ooo" \
                and groups[-1][0].get("block") == d.get("block"):
            groups[-1].append(d)
        else:
            groups.append([d])
    return groups


def wave_order(night: dict, g: list[dict]) -> list[dict]:
    """Reorder an ooo group by night['waves'][block]['order'] (list of seqs)."""
    if g[0].get("wave") != "ooo":
        return g
    waves = [w for w in night.get("waves", []) if w.get("kind") == "ooo"]
    b = g[0].get("block", 0)
    if b >= len(waves):
        return g
    order = waves[b]["order"]
    return sorted(g, key=lambda d: order.index(d["event"]["seq"]) if d["event"]["seq"] in order else 99)


async def replay(client: httpx.AsyncClient, night: dict, stagger: float = 0.02):
    """Returns list of (delivery, status, body)."""
    results = []
    for g in group_deliveries(night):
        g = wave_order(night, g)
        async def send(d, i):
            await asyncio.sleep(i * stagger)
            r = await client.post("/decide", json=d["event"])
            return d, r.status_code, r.json()
        results += await asyncio.gather(*(send(d, i) for i, d in enumerate(g)))
    return results


def make_client():
    from app.main import app
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=20)
