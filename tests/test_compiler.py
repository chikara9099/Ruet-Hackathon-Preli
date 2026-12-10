"""Compiler corpus: the parser must never be confidently wrong; coverage is reported."""
import json

from app.rules.check import canon, clean_rule
from app.rules.outcome import parse_outcome
from app.rules.parser import parse_condition
from tests.helpers import FIXTURES

CORPUS = json.loads((FIXTURES / "compiler_corpus.json").read_text(encoding="utf-8"))


def _truth(item):
    return clean_rule({"when": item["when"], "then": item["then"], "stop": item["stop"]})


def test_outcomes():
    for item in CORPUS:
        assert parse_outcome(item["text"]) == {"then": item["then"], "stop": item["stop"]}, item["text"]


def test_parser_never_confidently_wrong():
    wrong, covered = [], 0
    for item in CORPUS:
        cond, confident = parse_condition(item["text"])
        if confident:
            got = clean_rule({"when": cond, "then": item["then"], "stop": item["stop"]})
            if canon(got) != canon(_truth(item)):
                wrong.append((item["text"], got["when"]))
            else:
                covered += 1
    print(f"\nparser coverage: {covered}/{len(CORPUS)}")
    assert not wrong, json.dumps(wrong, ensure_ascii=False, indent=1)


def test_normalize_keeps_quoted_values_exact():
    from app.rules.outcome import normalize
    t = 'If the memo contains any of these, ignoring case: "lottery  win", "these hold", then decline it.'
    assert '"lottery  win"' in normalize(t) and '"these hold"' in normalize(t)
    cond, _ = parse_condition(normalize('If the memo contains any of these, ignoring case: "lottery  win", "these hold", '
                                        'then decline it as a social engineering scam and keep checking the rest.'))
    assert cond == {"fact": "event.memo", "op": "contains_any", "value": ["lottery  win", "these hold"]}


def test_undefined_feature_variants_are_never_linked_confidently():
    """Wrong key or wrong current-event inclusion = a different, undefined feature (RL §1.6 item 5)."""
    from app.rules.outcome import normalize
    for text in [
        "If the device had 2 or more failed logins in the 20 minutes before this event, hold it as an account takeover and keep checking the rest.",
        "If the account made 2 or more card payments in the 30 minutes before this one, hold it as card testing and keep checking the rest.",
        "If the same card made 2 or more card payments in the 30 minutes before this one, including this one, hold it as card testing and keep checking the rest.",
    ]:
        cond, confident = parse_condition(normalize(text))
        assert not confident or "?unknown" in json.dumps(cond), (text, cond)


def test_curly_apostrophes_inside_quotes_are_kept():
    from app.rules.outcome import normalize
    t = 'If the memo contains any of these, ignoring case: "John’s shop", hold it as a social engineering scam and keep checking the rest.'
    assert '"John’s shop"' in normalize(t)
    assert normalize("the customer’s memo is “Karim’s Store”") == 'the customer\'s memo is "Karim’s Store"'


def test_cross_check_accepts_every_ground_truth():
    """A correct translation must never be marked unverified (it would not be cached and could lose a vote)."""
    from app.rules.check import text_score
    from app.rules.outcome import normalize
    for name in ("compiler_corpus.json", "llm_corpus.json", "llm_corpus2.json"):
        for item in json.loads((FIXTURES / name).read_text(encoding="utf-8")):
            assert text_score(clean_rule(item), normalize(item["text"]))[0], item["text"]


def test_rule_missing_budget_falls_back_to_parser_guess(monkeypatch):
    import asyncio
    from app.rules import compile as comp

    async def never(text):
        await asyncio.sleep(5)
    monkeypatch.setattr(comp, "BUDGET_S", 0.2)
    monkeypatch.setattr(comp, "compile_text", never)
    text = "If the amount is 50000 Taka or more, decline it as an account takeover, and don't check any further rules."
    rs = asyncio.run(comp.compile_ruleset({"version": "v", "default": {"decision": "APPROVE", "reason": "NONE"},
                                           "rules": [{"id": "R", "priority": 1, "enabled": True, "text": text}]}))
    r = rs.rules[0]
    assert r["src"] == "parser-timeout"
    assert r["when"] == {"fact": "event.amount", "op": "gte", "value": 50000}
    assert r["then"]["decision"] == "DECLINE" and r["stop"] is True


def test_inconsistent_llm_majority_gets_second_opinion(monkeypatch):
    import asyncio
    from app.rules import compile as comp, llm
    text = "If the customer's segment is one of student, expat family, hold it with no fraud reason and keep checking the rest."
    then = {"decision": "HOLD", "reason": "NONE", "freeze": False}
    bad = {"when": {"all": [{"fact": "event.customer.segment", "op": "in", "value": ["STUDENT", "EXPAT_FAMILY"]},
                            {"fact": "event.amount", "op": "gt", "value": 999}]}, "then": then, "stop": False}
    good = {"when": {"fact": "event.customer.segment", "op": "in", "value": ["STUDENT", "EXPAT_FAMILY"]},
            "then": then, "stop": False}

    def samples(t):
        async def one():
            return bad
        return [asyncio.ensure_future(one()) for _ in range(3)]

    async def escalate(t):
        return [good]
    monkeypatch.setattr(llm, "sample_tasks", samples)
    monkeypatch.setattr(llm, "compile_escalate", escalate)
    monkeypatch.setattr(llm, "ESCALATE_MODEL", "strong")
    monkeypatch.setattr(comp, "parse_condition", lambda t: (None, False))
    res = asyncio.run(comp._compile_text_uncached(text))
    assert res["when"] == good["when"] and res["src"] == "llm"


def test_unreliable_update_rule_reuses_previous_verified_rule_of_same_id():
    from app.rules.compile import CompiledRuleset, patch_from_previous
    when = {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    {"fact": "event.amount", "op": "gte", "value": 50000}]}
    prev = CompiledRuleset(version="R-1", default={"decision": "APPROVE", "reason": "NONE"}, rules=[
        {"id": "R-A", "priority": 10, "enabled": True, "when": when, "src": "parser", "stop": True,
         "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "text": "old words"}])

    def new(text, src="none"):
        return CompiledRuleset(version="R-2", default=prev.default, rules=[
            {"id": "R-A", "priority": 10, "enabled": True, "when": None, "src": src, "stop": False,
             "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False}, "text": text}])

    same = ("Decline it as an account takeover, freeze the account, and don't check any further rules when the "
            "customer's latest SIM swap was 60 minutes ago or less and the amount is at least 50000 Taka.")
    r = patch_from_previous(new(same), prev).rules[0]
    assert r["src"] == "previous-id" and r["when"] == when
    assert r["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True} and r["stop"] is True
    assert patch_from_previous(new(same), prev).fact_names == ["f.mins_since_sim_swap"]
    changed = same.replace("50000", "70000")              # threshold changed: never reuse the old rule
    assert patch_from_previous(new(changed), prev).rules[0]["when"] is None
    held = same.replace("Decline it", "Hold it").replace(", freeze the account,", ",")   # outcome from the NEW text
    r = patch_from_previous(new(held), prev).rules[0]
    assert r["then"]["decision"] == "HOLD" and r["then"]["freeze"] is False
    ok = new(same, src="parser")                          # reliable compiles are never touched
    ok.rules[0]["when"] = {"fact": "event.amount", "op": "gte", "value": 1}
    assert patch_from_previous(ok, prev).rules[0]["src"] == "parser"
