"""Generate randomized test nights whose expected answers come from an ORACLE: our engine fed the
ground-truth compilation of every rule text (compiler bypassed). Replaying them against a live server
therefore measures the live English -> rule compilation (parser + LLM) end to end, facts included.

  python tools/make_nights.py --corpus tests/fixtures/llm_corpus.json --nights 8 --out tests/fixtures/gen
  python tools/replay.py tests/fixtures/gen/night_01.json --url https://...

Each night: SESSION_START with one ruleset (5 rules), ~70 events from fraud-ish "snippets", a RULES_UPDATE
to the next ruleset half-way, a couple of out-of-order pairs, SESSION_END.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("NW_CACHE_PATH", str(ROOT / "data" / "oracle_cache_unused.json"))
os.environ["OPENAI_API_KEY"] = ""          # the oracle must never call the LLM

from app.rules import compile as comp  # noqa: E402
from app.rules.check import clean_rule  # noqa: E402
from tests.helpers import make_client  # noqa: E402

DHAKA = timezone(timedelta(hours=6))
CUSTOMERS = {
    "C-1": dict(segment="SALARIED", age_band="26-35", avg_monthly_out=30000, home_geo="Rajshahi", account_age_days=1460, last_active_days=1),
    "C-2": dict(segment="ELDERLY", age_band="60+", avg_monthly_out=15000, home_geo="Dhaka", account_age_days=3000, last_active_days=400),
    "C-3": dict(segment="STUDENT", age_band="18-25", avg_monthly_out=0, home_geo="Khulna", account_age_days=12, last_active_days=0),
    "C-4": dict(segment="BUSINESS", age_band="46-59", avg_monthly_out=200000, home_geo="Dhaka", account_age_days=2000, last_active_days=2),
}
ACC = {"C-1": "A-1", "C-2": "A-2", "C-3": "A-3", "C-4": "A-4"}
BAL = {"A-1": 150000, "A-2": 120000, "A-3": 40000, "A-4": 900000}
GEOS = ["Dhaka", "Rajshahi", "Khulna", "Chattogram", "Sylhet"]
MEMOS = [None, None, "urgent", "Rent", "OTP দিন", "জরুরি টাকা", "gift", "invest bonus", "URGENT help"]
FIRST_SEEN = [None, None, "2026-12-01", "2026-12-09", "2025-06-01", "2026-12-05"]


class Gen:
    def __init__(self, seed: int, sid: str):
        self.r = random.Random(seed)
        self.sid = sid
        self.t = datetime(2026, 12, 10, 23, 35, 0, tzinfo=DHAKA)
        self.events: list[dict] = []
        self.money_seqs: list[int] = []

    def tick(self, lo=0, hi=4):
        self.t += timedelta(minutes=self.r.randint(lo, hi), seconds=self.r.randint(1, 59))

    def ev(self, typ, **kw):
        ts = self.t.strftime("%Y-%m-%dT%H:%M:%S+06:00")
        e = {"session_id": self.sid, "seq": 0, "type": typ, "ts": ts, "received_at": ts, **kw}
        self.events.append(e)
        return e

    def cust(self, c):
        return {"id": c, **CUSTOMERS[c]}

    def pick_c(self):
        return self.r.choice(list(CUSTOMERS))

    # --- primitive events
    def login(self, c, ok, dev=None):
        self.ev("LOGIN", customer=self.cust(c), device_id=dev or f"D-{c[-1]}", geo=self.r.choice(GEOS), success=ok)

    def transfer(self, c, amount=None, payee=None, rail=None, first_seen="rand", memo="rand", dev=None, geo=None):
        rail = rail or self.r.choice(["NPSB", "NPSB", "BEFTN", "RTGS", "INTERNAL"])
        if rail == "INTERNAL":
            payee = payee if payee and payee.startswith("A-") else self.r.choice([a for a in BAL if a != ACC[c]])
        else:
            payee = payee or self.r.choice(["X-1", "X-2", "X-3", "X-4", "X-5"])
        e = self.ev("TRANSFER", customer=self.cust(c), account_id=ACC[c],
                    amount=amount or self.r.choice([500, 900, 5000, 9999, 15000, 25000, 40000, 60000, 75000]),
                    rail=rail, device_id=dev or f"D-{c[-1]}", geo=geo or self.r.choice(GEOS),
                    counterparty={"account_id": payee, "bank": "Byte City Bank" if rail == "INTERNAL" else "Other Bank",
                                  "name": f"Payee {payee}",
                                  "first_seen": self.r.choice(FIRST_SEEN) if first_seen == "rand" else first_seen},
                    memo=self.r.choice(MEMOS) if memo == "rand" else memo)
        if self.r.random() < 0.15:
            del e["memo"]
        self.money_seqs.append(len(self.events) - 1)

    def card(self, c, amount=None, card=None):
        self.ev("CARD_TXN", customer=self.cust(c), account_id=ACC[c],
                amount=amount or self.r.choice([50, 80, 100, 150, 2500, 20000, 25000]), card_id=card or f"K-{c[-1]}",
                merchant={"id": self.r.choice(["M-1", "M-2", "M-3"]),
                          "category": self.r.choice(["GROCERY", "GAMING", "CRYPTO", "FUEL"]),
                          "country": self.r.choice(["BD", "BD", "US", "SG"])},
                entry_mode=self.r.choice(["ONLINE", "POS"]))
        self.money_seqs.append(len(self.events) - 1)

    def cashout(self, c, amount=None, agent=None):
        self.ev("MFS_CASHOUT", customer=self.cust(c), account_id=ACC[c],
                amount=amount or self.r.choice([2000, 5000, 10000, 12000]),
                agent_id=agent or self.r.choice(["AG-1", "AG-2", "AG-3", "AG-4"]), geo=self.r.choice(GEOS),
                memo=self.r.choice(MEMOS))
        self.money_seqs.append(len(self.events) - 1)

    def bill(self, c):
        self.ev("BILL_PAY", customer=self.cust(c), account_id=ACC[c], amount=self.r.choice([800, 1500, 3000]),
                biller_category=self.r.choice(["ELECTRICITY", "GAS", "WATER"]))
        self.money_seqs.append(len(self.events) - 1)

    # --- snippets
    def snip_ato(self):
        c = self.pick_c()
        dev = self.r.choice([None, "D-shared"])
        for _ in range(self.r.randint(1, 3)):
            self.login(c, False, dev); self.tick(0, 2)
        k = self.r.random()
        if k < 0.35:
            self.ev("SIM_SWAP", customer=self.cust(c))
        elif k < 0.7:
            self.ev("PASSWORD_RESET", customer=self.cust(c), device_id=dev or f"D-{c[-1]}",
                    method=self.r.choice(["SMS_OTP", "CALL_CENTER"]))
        else:
            self.ev("DEVICE_CHANGE", customer=self.cust(c), old_device_id=f"D-{c[-1]}",
                    new_device_id=self.r.choice(["D-evil", "D-new"]))
        self.tick(0, 3)
        self.login(c, True, dev); self.tick(0, 2)
        self.transfer(c, first_seen=None, dev=dev)

    def snip_card_test(self):
        c = self.pick_c(); card = f"K-{c[-1]}"
        for _ in range(self.r.randint(2, 4)):
            self.card(c, self.r.choice([50, 80, 100]), card); self.tick(0, 1)
        self.card(c, self.r.choice([20000, 25000]), card)

    def snip_mule(self):
        payee = self.r.choice(["X-mule", "X-9"])
        for c in self.r.sample(list(CUSTOMERS), self.r.randint(2, 4)):
            self.transfer(c, payee=payee, rail="NPSB", first_seen=None); self.tick(0, 3)
        c = self.pick_c()
        for _ in range(self.r.randint(1, 3)):
            self.cashout(c); self.tick(0, 4)

    def snip_benef(self):
        c = self.pick_c(); payee = self.r.choice(["X-7", "X-8"])
        self.ev("BENEFICIARY_ADD", customer=self.cust(c), beneficiary={"account_id": payee, "bank": "Other Bank", "name": "New"})
        self.tick(0, 20)
        self.transfer(c, payee=payee, rail="NPSB", first_seen=None)

    def snip_normal(self):
        c = self.pick_c()
        k = self.r.random()
        if k < 0.3:
            self.transfer(c)
        elif k < 0.5:
            self.bill(c)
        elif k < 0.65:
            self.card(c)
        elif k < 0.8:
            self.ev("SALARY_CREDIT", customer=self.cust(c), account_id=ACC[c], amount=50000, source="Byte Corp")
        elif k < 0.9:
            self.ev("REMITTANCE_IN", customer=self.cust(c), account_id=ACC[c], amount=30000, source_country="AE")
        else:
            self.cashout(c)

    def snip_verdict(self):
        if not self.money_seqs:
            return
        idx = self.r.choice(self.money_seqs)
        self.ev("ANALYST_VERDICT", ref_seq=idx + 2, verdict=self.r.choice(["FRAUD", "LEGIT"]))  # seq = idx + 2

    def build(self, n_snips: int):
        snips = [self.snip_ato, self.snip_card_test, self.snip_mule, self.snip_benef, self.snip_normal,
                 self.snip_normal, self.snip_verdict]
        for _ in range(n_snips):
            self.r.choice(snips)()
            self.tick(0, 6)


def ruleset(items, version):
    return {"version": version, "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": it["id"], "priority": 10 * (i + 1), "enabled": True, "text": it["text"]}
                      for i, it in enumerate(items)]}


def make_night(idx: int, groups: list[list[dict]], seed: int) -> dict:
    sid = f"GEN-{idx:02d}"
    g = Gen(seed, sid)
    g.build(14)
    body = g.events
    half = len(body) // 2
    upd_t = body[half - 1]["ts"]
    upd = {"session_id": sid, "seq": 0, "type": "RULES_UPDATE", "ts": upd_t, "received_at": upd_t,
           "rules": ruleset(groups[(idx + 1) % len(groups)], f"G{(idx + 1) % len(groups)}")}
    # RULES_UPDATE must have ts strictly greater than the previous event: bump the rest by 1 s if needed
    events = body[:half] + [upd] + body[half:]
    prev = None
    for e in events:
        t = datetime.fromisoformat(e["ts"])
        if prev is not None and t <= prev:
            t = prev + timedelta(seconds=1)
        e["ts"] = e["received_at"] = t.strftime("%Y-%m-%dT%H:%M:%S+06:00")
        prev = t
    start_ts = (datetime.fromisoformat(events[0]["ts"]) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S+06:00")
    start = {"session_id": sid, "seq": 0, "type": "SESSION_START", "ts": start_ts, "received_at": start_ts,
             "config": {"night_start": start_ts, "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": 3,
                        "gap_timeout_ms": 1500,
                        "accounts": [{"account_id": a, "customer_id": f"C-{a[-1]}", "balance": b} for a, b in BAL.items()],
                        "rules": ruleset(groups[idx % len(groups)], f"G{idx % len(groups)}")}}
    end_t = (prev + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S+06:00")
    end = {"session_id": sid, "seq": 0, "type": "SESSION_END", "ts": end_t, "received_at": end_t}
    allev = [start] + events + [end]
    old_to_new = {}
    for i, e in enumerate(allev):
        old_to_new[id(e)] = i + 1
        e["seq"] = i + 1
    # verdict ref_seq were computed on the body index; recompute: body index k -> seq of body[k]
    for e in allev:
        if e["type"] == "ANALYST_VERDICT":
            k = e["ref_seq"] - 2
            e["ref_seq"] = body[k]["seq"] if 0 <= k < len(body) else 1
    # out-of-order pairs
    waves, deliveries = [], []
    r = random.Random(seed + 1)
    ooo_at = set(r.sample(range(2, len(allev) - 2), 2))
    i = 0
    while i < len(allev):
        e = allev[i]
        if i in ooo_at and i + 1 < len(allev) - 1:
            pair = [allev[i], allev[i + 1]]
            waves.append({"kind": "ooo", "order": [pair[1]["seq"], pair[0]["seq"]]})
            for p in pair:
                deliveries.append({"event": p, "wave": "ooo", "block": len(waves) - 1})
            i += 2
            continue
        deliveries.append({"event": e, "wave": "seq"})
        i += 1
    return {"night": sid, "path": "main", "waves": waves, "deliveries": deliveries}


async def oracle(nights: list[dict], corpus: list[dict]):
    for it in corpus:
        comp._cache[comp._key(it["text"])] = {**clean_rule(it), "src": "oracle"}
    async with make_client() as c:
        for n in nights:
            for d in n["deliveries"]:  # in seq order: the oracle answers are order-independent
                pass
            for e in sorted((d["event"] for d in n["deliveries"]), key=lambda e: e["seq"]):
                r = await c.post("/decide", json=e)
                d = next(d for d in n["deliveries"] if d["event"]["seq"] == e["seq"])
                d["status"], d["body"] = r.status_code, r.json()
                assert r.status_code == 200, (e, r.text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default=str(ROOT / "tests/fixtures/llm_corpus.json"))
    ap.add_argument("--nights", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default=str(ROOT / "tests/fixtures/gen"))
    a = ap.parse_args()
    corpus = json.loads(Path(a.corpus).read_text(encoding="utf-8"))
    groups = [corpus[i:i + 5] for i in range(0, len(corpus), 5)]
    nights = [make_night(i, groups, a.seed + i) for i in range(a.nights)]
    asyncio.run(oracle(nights, corpus))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stats = {}
    for n in nights:
        (out / f"{n['night'].lower()}.json").write_text(json.dumps(n, ensure_ascii=False, indent=1), encoding="utf-8")
        for d in n["deliveries"]:
            b = d["body"]
            if b.get("decision") in ("APPROVE", "HOLD", "DECLINE"):
                for rid in b.get("matched_rules", []):
                    stats[rid] = stats.get(rid, 0) + 1
                stats[b["decision"]] = stats.get(b["decision"], 0) + 1
    print(f"wrote {len(nights)} nights to {out}")
    print("decisions / rule matches:", json.dumps(dict(sorted(stats.items()))))


if __name__ == "__main__":
    main()
