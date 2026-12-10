import asyncio

from app.rules import compile as comp
from app.rules.outcome import parse_outcome
from tests.helpers import load_night, make_client, replay

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts")

R_ATO_02 = {"when": {"all": [
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
    {"fact": "counterparty.is_new", "op": "eq", "value": True},
    {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
             {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
    "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True}
R_ATO_03 = {"when": {"all": [
    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
    "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False}


def _seed_cache(night):
    """Engine test: make the compiler return the official compilation (RL §1.7)."""
    for d in night["deliveries"]:
        ev = d["event"]
        rs = ev.get("config", {}).get("rules") if ev["type"] == "SESSION_START" else ev.get("rules")
        if not rs:
            continue
        for r in rs["rules"]:
            truth = R_ATO_02 if r["id"] == "R-ATO-02" else R_ATO_03
            comp._cache[comp._key(r["text"])] = {**truth, "src": "test"}


def test_outcomes_parse():
    night = load_night("night0.json")
    texts = [r["text"] for d in night["deliveries"]
             for r in ((d["event"].get("config") or {}).get("rules") or d["event"].get("rules") or {"rules": []})["rules"]]
    got = [parse_outcome(t) for t in texts]
    assert got[0] == {"then": R_ATO_02["then"], "stop": True}
    assert got[1] == {"then": R_ATO_02["then"], "stop": True}
    assert got[2] == {"then": R_ATO_03["then"], "stop": False}


def test_night0_replay():
    night = load_night("night0.json")
    _seed_cache(night)

    async def run():
        async with make_client() as c:
            return await replay(c, night)

    for d, status, body in asyncio.run(run()):
        assert status == d["status"], (d["event"]["seq"], status, body)
        for k in GRADED:
            if k in d["body"]:
                assert body.get(k) == d["body"][k], (d["event"]["seq"], k, body.get(k), d["body"][k])
