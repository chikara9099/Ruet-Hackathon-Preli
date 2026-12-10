"""Engine scenarios with hand-seeded compiled rules (compiler bypassed via the cache)."""
import asyncio
import itertools
import random

from app.rules import compile as comp
from tests.helpers import make_client

_ids = itertools.count()
CUST = {"segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000, "home_geo": "Rajshahi",
        "account_age_days": 1000, "last_active_days": 1}


def rule(rid, when, decision="HOLD", reason="ACCOUNT_TAKEOVER", freeze=False, stop=False, priority=10, enabled=True):
    text = f"__test_rule_{next(_ids)}__"
    comp._cache[comp._key(text)] = {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze},
                                    "stop": stop, "src": "test"}
    return {"id": rid, "priority": priority, "enabled": enabled, "text": text}


def ts(minute: int, second: int = 0) -> str:
    h, m = 22 + minute // 60, minute % 60
    return f"2026-12-10T{h:02d}:{m:02d}:{second:02d}+06:00"


class Night:
    def __init__(self, rules, accounts=None, cap=5, gap_ms=300, default=("APPROVE", "NONE")):
        self.sid = f"T-{next(_ids)}"
        self.seq = 1
        self.accounts = accounts or [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                                     {"account_id": "A-2", "customer_id": "C-2", "balance": 1000}]
        self.start = self.ev("SESSION_START", 0, config={
            "night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": cap,
            "gap_timeout_ms": gap_ms, "accounts": self.accounts,
            "rules": {"version": "T", "default": {"decision": default[0], "reason": default[1]}, "rules": rules}})

    def ev(self, typ, minute, second=0, **kw):
        e = {"session_id": self.sid, "seq": self.seq, "type": typ, "ts": ts(minute, second),
             "received_at": ts(minute, second), **kw}
        self.seq += 1
        return e

    def cust(self, cid="C-1"):
        return {"id": cid, **CUST}

    def transfer(self, minute, amount, acc="A-1", cid="C-1", payee="X-1", rail="NPSB", first_seen=None, second=0):
        return self.ev("TRANSFER", minute, second, customer=self.cust(cid), account_id=acc, amount=amount, rail=rail,
                       device_id="D-1", geo="Dhaka",
                       counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen})


def run(coro):
    return asyncio.run(coro)


async def post(c, e):
    r = await c.post("/decide", json=e)
    return r.status_code, r.json()


def test_validation_errors():
    async def go():
        async with make_client() as c:
            n = Night([])
            assert (await post(c, n.start))[0] == 200
            r = await c.post("/decide", content=b"{not json")
            assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"})
            r = await c.post("/decide", content=b"[1,2]")
            assert r.json() == {"error": "MALFORMED_JSON"}
            e = n.transfer(1, 100); n.seq -= 1
            bad = dict(e, amount=True)
            assert await post(c, bad) == (400, {"error": "INVALID_FIELD"})
            bad = dict(e, amount=-5)
            assert await post(c, bad) == (400, {"error": "INVALID_FIELD"})
            bad = {k: v for k, v in e.items() if k != "rail"}
            assert await post(c, bad) == (400, {"error": "MISSING_FIELD"})
            bad = dict(e, rail="SWIFT")
            assert await post(c, bad) == (400, {"error": "INVALID_FIELD"})
            bad = dict(e, ts="2026-12-10 22:01:00")
            assert await post(c, bad) == (400, {"error": "INVALID_FIELD"})
            bad = dict(e, type="WIRE")
            assert await post(c, bad) == (400, {"error": "UNKNOWN_TYPE"})
            bad = dict(e, session_id="nope")
            assert await post(c, bad) == (400, {"error": "UNKNOWN_SESSION"})
            bad = dict(e, account_id="A-999")
            assert await post(c, bad) == (400, {"error": "UNKNOWN_ACCOUNT"})
            bad = dict(e, rail="INTERNAL")
            assert await post(c, bad) == (400, {"error": "UNKNOWN_ACCOUNT"})
            cp = dict(e["counterparty"]); del cp["first_seen"]
            assert await post(c, dict(e, counterparty=cp)) == (400, {"error": "MISSING_FIELD"})
            # the invalid ones did not take the seq: the valid one still works
            st, b = await post(c, dict(e, memo=None))
            assert st == 200 and b["decision"] == "APPROVE" and b["balance_after"] == 99900
    run(go())


def test_duplicates_mismatch_and_rules_update():
    async def go():
        async with make_client() as c:
            n = Night([rule("R1", {"fact": "event.amount", "op": "gte", "value": 500}, "DECLINE", "MULE_ACTIVITY")])
            await post(c, n.start)
            t1 = n.transfer(1, 600)
            first = await post(c, t1)
            assert first[1]["decision"] == "DECLINE"
            upd = n.ev("RULES_UPDATE", 2, rules={"version": "T2", "default": {"decision": "APPROVE", "reason": "NONE"},
                                                "rules": []})
            assert (await post(c, upd))[1]["decision"] == "ACK"
            assert await post(c, dict(t1, received_at=ts(5))) == first      # duplicate after update
            assert await post(c, dict(t1, amount=601)) == (409, {"error": "PAYLOAD_MISMATCH"})
            t2 = n.transfer(3, 600)
            assert (await post(c, t2))[1]["decision"] == "APPROVE"
    run(go())


def test_out_of_order_and_gap_timeout():
    async def go():
        async with make_client() as c:
            n = Night([rule("R1", {"fact": "f.failed_logins_30m", "op": "gte", "value": 1})], gap_ms=300)
            await post(c, n.start)
            login = n.ev("LOGIN", 1, customer=n.cust(), device_id="D", geo="Dhaka", success=False)
            lost = n.ev("SIM_SWAP", 2, customer=n.cust())
            t = n.transfer(3, 100)
            # send transfer first, then the login; the SIM swap is lost
            res = await asyncio.gather(post(c, t), asyncio.sleep(0.05, result=None))
            st, b = res[0] if res[0] else (None, None)
            # login arrived after transfer would have waited; transfer is processed after gap timeout
            # (login was never sent in this flow, so both 2 and 3 are given up)
            assert st == 200
            assert b["facts"]["f.failed_logins_30m"] == 0
            assert await post(c, login) == (409, {"error": "STALE_SEQ"})
            assert await post(c, lost) == (409, {"error": "STALE_SEQ"})
    run(go())


def test_ooo_wave_reorders():
    async def go():
        async with make_client() as c:
            n = Night([rule("R1", {"fact": "f.failed_logins_30m", "op": "gte", "value": 2})])
            await post(c, n.start)
            l1 = n.ev("LOGIN", 1, customer=n.cust(), device_id="D", geo="Dhaka", success=False)
            l2 = n.ev("LOGIN", 2, customer=n.cust(), device_id="D", geo="Dhaka", success=False)
            t = n.transfer(3, 100)

            async def later(e, d):
                await asyncio.sleep(d)
                return await post(c, e)
            r = await asyncio.gather(later(t, 0), later(l2, 0.03), later(l1, 0.06))
            assert r[0][1]["decision"] == "HOLD" and r[0][1]["facts"]["f.failed_logins_30m"] == 2
            assert r[0][1]["balance_after"] == 99900
    run(go())


def test_burst_never_overdraws():
    async def go():
        async with make_client() as c:
            n = Night([])
            await post(c, n.start)
            evs = [n.transfer(1, 10000, second=i) for i in range(30)]
            order = evs[:]
            random.Random(7).shuffle(order)
            res = await asyncio.gather(*(post(c, e) for e in order))
            by_seq = {e["seq"]: r for e, r in zip(order, res)}
            approved = [s for s, (st, b) in by_seq.items() if b["decision"] == "APPROVE"]
            assert len(approved) == 10 and sorted(approved) == [e["seq"] for e in evs[:10]]
            last = by_seq[evs[-1]["seq"]][1]
            assert last["reason_codes"] == ["INSUFFICIENT_FUNDS"] and last["balance_after"] == 0
    run(go())


def test_internal_hold_verdicts_capacity_freeze():
    async def go():
        async with make_client() as c:
            hold = rule("H", {"fact": "event.amount", "op": "gte", "value": 1000})
            frz = rule("F", {"fact": "event.amount", "op": "eq", "value": 777}, "DECLINE", "MULE_ACTIVITY",
                       freeze=True, stop=True, priority=1)
            n = Night([hold, frz], cap=2)
            await post(c, n.start)
            # INTERNAL approve credits receiver immediately
            st, b = await post(c, n.transfer(1, 500, payee="A-2", rail="INTERNAL"))
            assert b["decision"] == "APPROVE" and b["balance_after"] == 99500
            # HOLD x2 uses capacity, third becomes APPROVE HOLD_CAPACITY_EXCEEDED
            h1 = n.transfer(2, 2000, payee="A-2", rail="INTERNAL")
            assert (await post(c, h1))[1]["decision"] == "HOLD"
            h2 = n.transfer(3, 3000, payee="X-9")
            assert (await post(c, h2))[1]["balance_after"] == 99500 - 2000 - 3000
            st, b = await post(c, n.transfer(4, 1500))
            assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert b["matched_rules"] == ["H"]
            # LEGIT on internal hold credits receiver; FRAUD on h2 releases and confirms payee
            await post(c, n.ev("ANALYST_VERDICT", 5, ref_seq=h1["seq"], verdict="LEGIT"))
            await post(c, n.ev("ANALYST_VERDICT", 6, ref_seq=h2["seq"], verdict="FRAUD"))
            await post(c, n.ev("ANALYST_VERDICT", 7, ref_seq=h2["seq"], verdict="FRAUD"))   # repeat: nothing
            st, b = await post(c, n.ev("SALARY_CREDIT", 8, customer=n.cust("C-2"), account_id="A-2", amount=1, source="S"))
            assert b["balance_after"] == 1000 + 500 + 2000 + 1
            st, b = await post(c, n.transfer(9, 10))
            assert b["balance_after"] == 99500 - 2000 - 1500 - 10
            # next hour: capacity again
            st, b = await post(c, n.transfer(61, 1000))
            assert b["decision"] == "HOLD"
            # freeze
            st, b = await post(c, n.transfer(62, 777))
            assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["matched_rules"] == ["F"]
            st, b = await post(c, n.transfer(63, 5))
            assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["matched_rules"] == []
            st, b = await post(c, n.ev("REMITTANCE_IN", 64, customer=n.cust(), account_id="A-1", amount=5,
                                       source_country="AE"))
            assert b["decision"] == "APPROVE"
    run(go())


def test_confirmed_fraud_and_facts():
    async def go():
        async with make_client() as c:
            r = rule("CF", {"all": [{"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                                    {"fact": "f.card_30m", "op": "is_missing"},
                                    {"not": {"fact": "event.merchant.country", "op": "neq", "value": "BD"}}]},
                     "DECLINE", "MULE_ACTIVITY")
            n = Night([r])
            await post(c, n.start)
            t1 = n.transfer(1, 100, payee="X-bad")
            st, b = await post(c, t1)
            assert b["facts"] == {"counterparty.confirmed_fraud": False, "f.card_30m": None}
            await post(c, n.ev("ANALYST_VERDICT", 2, ref_seq=t1["seq"], verdict="FRAUD"))
            st, b = await post(c, n.transfer(3, 100, payee="X-bad", acc="A-2", cid="C-2"))
            assert b["decision"] == "DECLINE" and b["facts"]["counterparty.confirmed_fraud"] is True
    run(go())


def test_json_edge_cases():
    async def go():
        async with make_client() as c:
            n = Night([])
            await post(c, n.start)
            e = n.transfer(1, 2 ** 70)               # beyond 64 bits: still a valid integer amount
            r = await c.post("/decide", content=__import__("json").dumps(e).encode())
            assert r.status_code == 200 and r.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            r = await c.post("/decide", content=b'{"session_id": "x", "seq": NaN}')
            assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"})
            r = await c.post("/decide", content=b"\xff\xfe{}")
            assert r.json() == {"error": "MALFORMED_JSON"}
            e2 = n.transfer(2, 1.5)                    # float amount -> INVALID_FIELD
            assert await post(c, e2) == (400, {"error": "INVALID_FIELD"})
    run(go())


def test_unlisted_fields_are_ignored():
    async def go():
        async with make_client() as c:
            r = rule("G", {"any": [{"fact": "txn.geo_is_home", "op": "eq", "value": False},
                                   {"fact": "f.dev_fail_30m", "op": "gte", "value": 0}]}, "DECLINE", "MULE_ACTIVITY")
            n = Night([r])
            await post(c, n.start)
            e = n.ev("CARD_TXN", 1, customer=n.cust(), account_id="A-1", amount=100, card_id="K-1",
                     merchant={"id": "M", "category": "GROCERY", "country": "BD", "geo": "x"}, entry_mode="POS",
                     geo="Dhaka", device_id="D-9", channel="APP")          # geo/device_id are not CARD_TXN fields
            st, b = await post(c, e)
            assert b["decision"] == "APPROVE" and b["facts"] == {"txn.geo_is_home": None, "f.dev_fail_30m": None}
    run(go())


def test_huge_seq_does_not_freeze():
    async def go():
        async with make_client() as c:
            n = Night([], gap_ms=100)
            await post(c, n.start)
            e = n.transfer(1, 100)
            e["seq"] = 10 ** 9
            t0 = asyncio.get_running_loop().time()
            st, b = await asyncio.wait_for(post(c, e), 5)
            assert st == 200 and b["decision"] == "APPROVE"
            assert asyncio.get_running_loop().time() - t0 < 3
            e2 = n.transfer(2, 100); e2["seq"] = 5
            assert await post(c, e2) == (409, {"error": "STALE_SEQ"})
    run(go())


def test_giveup_not_blocked_by_slow_compile(monkeypatch):
    import app.sequencer as sq
    import app.session as ss
    monkeypatch.setattr(ss, "GAP_GRACE_S", 0.0)
    real = sq.compile_ruleset

    async def slow(rs):
        if rs.get("version") == "SLOW":
            await asyncio.sleep(1.5)
        return await real(rs)
    monkeypatch.setattr(sq, "compile_ruleset", slow)

    async def go():
        async with make_client() as c:
            n = Night([], gap_ms=200)
            await post(c, n.start)
            upd = n.ev("RULES_UPDATE", 1, rules={"version": "SLOW", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []})
            lost = n.transfer(2, 100)
            after = n.transfer(3, 200)

            async def late():
                await asyncio.sleep(0.8)          # well after the 200 ms give-up, while the compile still runs
                return await post(c, lost)
            r_upd, r_after, r_late = await asyncio.gather(post(c, upd), post(c, after), late())
            assert r_upd[1]["decision"] == "ACK"
            assert r_late == (409, {"error": "STALE_SEQ"})
            assert r_after[1]["balance_after"] == 100000 - 200
    run(go())


def test_earlier_event_not_blocked_by_later_compile(monkeypatch):
    """The request that fills a gap answers when ITS event is done, not after the later events it unblocks."""
    import app.sequencer as sq
    real = sq.compile_ruleset

    async def slow(rs):
        if rs.get("version") == "SLOW":
            await asyncio.sleep(2.0)
        return await real(rs)
    monkeypatch.setattr(sq, "compile_ruleset", slow)

    async def go():
        async with make_client() as c:
            n = Night([], gap_ms=1500)
            await post(c, n.start)
            login = n.ev("LOGIN", 1, customer=n.cust(), device_id="D-1", geo="Dhaka", success=True)
            upd = n.ev("RULES_UPDATE", 2, rules={"version": "SLOW", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []})
            t_upd = asyncio.ensure_future(post(c, upd))          # seq 3 first: buffered behind the missing seq 2
            await asyncio.sleep(0.05)
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            st, b = await post(c, login)
            assert (st, b["decision"]) == (200, "ACK")
            assert loop.time() - t0 < 0.5                       # not the 2 s compile of seq 3
            assert (await t_upd)[1]["decision"] == "ACK"
    run(go())


def test_account_fields_on_non_money_event_are_ignored():
    async def go():
        async with make_client() as c:
            n = Night([])
            await post(c, n.start)
            for extra in ({"account_id": "A-999", "amount": 5}, {"account_id": ["x"], "amount": 5}):
                e = n.ev("LOGIN", 1, customer=n.cust(), device_id="D-1", geo="Dhaka", success=True, **extra)
                st, b = await post(c, e)
                assert (st, b["decision"]) == (200, "ACK"), (extra, st, b)
    run(go())


def test_reason_codes_only_from_winning_decision():
    async def go():
        async with make_client() as c:
            h = rule("H", {"fact": "event.amount", "op": "gte", "value": 100}, "HOLD", "MULE_ACTIVITY", priority=1)
            d = rule("D", {"fact": "event.amount", "op": "gte", "value": 100}, "DECLINE", "ACCOUNT_TAKEOVER", priority=2)
            d2 = rule("D2", {"fact": "event.amount", "op": "gte", "value": 100}, "DECLINE", "CARD_TESTING", priority=3)
            a = rule("A", {"fact": "event.amount", "op": "gte", "value": 100}, "APPROVE", "NONE", priority=4)
            n = Night([h, d, d2, a])
            await post(c, n.start)
            st, b = await post(c, n.transfer(1, 500))
            assert b["decision"] == "DECLINE"
            assert b["matched_rules"] == ["H", "D", "D2", "A"]
            assert b["reason_codes"] == ["ACCOUNT_TAKEOVER", "CARD_TESTING"]
            # duplicate with a different received_at only -> same stored answer
            n2 = n.transfer(2, 50); first = await post(c, n2)
            assert await post(c, dict(n2, received_at="2026-12-10T23:59:59+06:00")) == first
    run(go())
