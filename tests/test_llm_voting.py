"""Early-exit voting with a fake LLM (no network)."""
import asyncio
import json

from app.rules import compile as comp
from app.rules import llm

TEXT = ("If the number of card payments of at most 100 Taka on the same card in the 10 minutes before this one "
        "is 3 or more, hold it as card testing and keep checking the rest.")
GOOD = {"when": {"fact": "f.small_card_10m", "op": "gte", "value": 3},
        "then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": False}, "stop": False}
BAD = {"when": {"fact": "f.card_count_10m", "op": "gte", "value": 3},
       "then": {"decision": "HOLD", "reason": "CARD_TESTING", "freeze": False}, "stop": False}


def _fake(monkeypatch, answers, delays):
    calls = {"n": 0, "done": 0}

    async def one(text, temperature, model=None):
        i = calls["n"]; calls["n"] += 1
        await asyncio.sleep(delays[i])
        calls["done"] += 1
        return json.loads(json.dumps(answers[i]))
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "_one", one)
    monkeypatch.setattr(llm, "ESCALATE_MODEL", "")
    return calls


def test_majority_wins_and_exits_early(monkeypatch):
    calls = _fake(monkeypatch, [GOOD, BAD, GOOD], [0.01, 0.02, 0.03])
    res = asyncio.run(comp._compile_text_uncached(TEXT))
    assert res["when"] == GOOD["when"] and res["src"] == "llm"


def test_slow_third_sample_not_awaited(monkeypatch):
    calls = _fake(monkeypatch, [GOOD, GOOD, BAD], [0.01, 0.02, 3.0])
    t = asyncio.run(asyncio.wait_for(comp._compile_text_uncached(TEXT), 1.0))
    assert t["when"] == GOOD["when"] and calls["done"] == 2
