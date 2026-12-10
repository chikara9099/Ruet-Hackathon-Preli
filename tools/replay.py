"""Replay a night file (Night_Watch_Night_0.json format) against a running service and diff the answers.

  python tools/replay.py tests/fixtures/night0.json --url http://localhost:8000 [--copies 20] [--load]

--copies N runs N copies of the night concurrently, each with its own session_id (load + isolation test).
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import os
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.helpers import group_deliveries, wave_order  # noqa: E402

DEADLINE_S = 8.0   # grader's per-request timeout
GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts")


async def play(client, night, suffix: str, stagger: float):
    night = copy.deepcopy(night)
    for d in night["deliveries"]:
        d["event"]["session_id"] += suffix
    fails, lat = [], []
    for g in group_deliveries(night):
        g = wave_order(night, g)

        async def send(d, i):
            await asyncio.sleep(i * stagger)
            t0 = time.perf_counter()
            r = await client.post("/decide", json=d["event"])
            dt = time.perf_counter() - t0
            lat.append(dt)
            if dt > DEADLINE_S:   # the grader times out at 8 s: every check on that event fails (PS §5.1)
                return d, f"TIMEOUT {dt:.2f}s", {}
            try:
                body = r.json()
            except Exception:  # noqa: BLE001
                body = {"_raw": r.text}
            return d, r.status_code, body
        for d, st, body in await asyncio.gather(*(send(d, i) for i, d in enumerate(g))):
            seq = d["event"]["seq"]
            if st != d["status"]:
                fails.append(f"seq {seq}: status {st} != {d['status']} {body}")
                continue
            for k in GRADED:
                if k in d["body"] and body.get(k) != d["body"][k]:
                    fails.append(f"seq {seq}: {k} {body.get(k)!r} != {d['body'][k]!r}")
            if "error" in d["body"] and body.get("error") != d["body"]["error"]:
                fails.append(f"seq {seq}: error {body.get('error')} != {d['body']['error']}")
    return fails, lat


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("night")
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--copies", type=int, default=1)
    ap.add_argument("--stagger", type=float, default=0.05)
    a = ap.parse_args()
    night = json.loads(Path(a.night).read_text(encoding="utf-8"))
    run_id = f"{int(time.time())}-{os.urandom(3).hex()}"
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=200)
    async with httpx.AsyncClient(base_url=a.url, timeout=15, limits=limits) as c:
        h = await c.get("/health")
        print("health:", h.status_code, h.text)
        res = await asyncio.gather(*(play(c, night, f"-{run_id}-{i}", a.stagger) for i in range(a.copies)))
    lat = sorted(x for _, l in res for x in l)
    nfail = sum(len(f) for f, _ in res)
    for f, _ in res[:1]:
        for line in f:
            print("FAIL", line)
    p = lambda q: lat[min(len(lat) - 1, int(q * len(lat)))] * 1000  # noqa: E731
    print(f"nights={a.copies} requests={len(lat)} fails={nfail} p50={p(.5):.0f}ms p99={p(.99):.0f}ms max={lat[-1]*1000:.0f}ms")
    sys.exit(1 if nfail else 0)


if __name__ == "__main__":
    asyncio.run(main())
