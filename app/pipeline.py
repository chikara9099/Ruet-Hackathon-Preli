"""Applies one in-order event to a session (Problem Statement §10). Synchronous: no awaits."""
from __future__ import annotations

from .evaluator import eval_cond
from .features import MISSING, FactContext, Rec
from .rules.keywords import MONEY_IN_TYPES, MONEY_OUT_TYPES
from .session import Hold, Session
from .timeutil import dhaka_hour_key

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
_STRICT = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def ack() -> dict:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def combine(matched: list[dict], default: dict) -> tuple[str, list[str]]:
    """Final decision + reason codes from matched rules (see docs/SPEC_NOTES.md)."""
    if not matched:
        return default["decision"], [default.get("reason") or "NONE"]
    decision = max((r["then"]["decision"] for r in matched), key=lambda d: _STRICT[d])
    reasons: list[str] = []
    for r in matched:
        if r["then"]["decision"] != decision:
            continue    # organizer clarification: reasons only from matched rules with the winning decision
        rc = r["then"]["reason"]
        if rc != "NONE" and rc not in reasons:
            reasons.append(rc)
    return decision, reasons or ["NONE"]


def _fmt(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _explain(decision, reasons, matched_ids, facts) -> str:
    who = ", ".join(matched_ids) if matched_ids else "default"
    s = f"{decision} by {who} ({', '.join(reasons)})"
    if facts:
        s += "; facts: " + ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
    return s + "."


def apply_event(s: Session, rec: Rec) -> tuple[int, dict]:
    typ = rec.type
    ev = rec.ev
    try:
        if typ in MONEY_IN_TYPES or typ in MONEY_OUT_TYPES:
            return 200, _money(s, rec)
        if typ == "ANALYST_VERDICT":
            _verdict(s, rec)
        if typ == "SESSION_END":
            pass
        return 200, ack()
    finally:
        s.history.append(rec)
        s.events[rec.seq] = rec
        _ = ev


def _money(s: Session, rec: Rec) -> dict:
    ev = rec.ev
    acc_id = ev["account_id"]
    amt = ev["amount"]
    acc = s.accounts[acc_id]

    # 1. money in
    if rec.type in MONEY_IN_TYPES:
        acc["available"] += amt
        return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                "balance_after": acc["available"], "facts": {},
                "explanation": f"APPROVE: {rec.type} of {amt} credited to {acc_id}."}
    # 2. frozen
    if acc_id in s.frozen:
        return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [], "actions": [],
                "balance_after": acc["available"], "facts": {},
                "explanation": f"DECLINE: account {acc_id} is frozen."}
    # 3. funds
    if acc["available"] < amt:
        return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [], "actions": [],
                "balance_after": acc["available"], "facts": {},
                "explanation": f"DECLINE: available balance {acc['available']} is lower than amount {amt}."}

    # 4. rules
    rs = s.ruleset
    ctx = FactContext(s, rec, acc["available"])
    matched: list[dict] = []
    for r in rs.rules:
        if not r["enabled"] or r["when"] is None:
            continue
        if eval_cond(r["when"], ctx.get):
            matched.append(r)
            if r["stop"]:
                break
    decision, reasons = combine(matched, rs.default)
    matched_ids = [r["id"] for r in matched]
    facts = {}
    for name in rs.fact_names:
        v = ctx.get(name)
        facts[name] = None if v is MISSING else v

    # 5. hold capacity
    if decision == "HOLD":
        hk = dhaka_hour_key(rec.t)
        used = s.capacity_used.get(hk, 0)
        if used >= s.capacity_per_hour:
            decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
        else:
            s.capacity_used[hk] = used + 1

    # 6. freeze
    actions = []
    if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"].get("freeze")
                                     for r in matched):
        actions = [{"type": "FREEZE", "account_id": acc_id}]
        s.frozen.add(acc_id)

    # 7. apply
    internal_to = None
    if rec.type == "TRANSFER" and ev.get("rail") == "INTERNAL":
        internal_to = ev["counterparty"]["account_id"]
    if decision == "APPROVE":
        acc["available"] -= amt
        if internal_to is not None and internal_to in s.accounts:
            s.accounts[internal_to]["available"] += amt
    elif decision == "HOLD":
        acc["available"] -= amt
        s.holds[rec.seq] = Hold(rec.seq, acc_id, amt, internal_to)

    expl = _explain(decision, reasons, matched_ids, facts)
    if reasons == ["HOLD_CAPACITY_EXCEEDED"]:
        expl = f"APPROVE: rules said HOLD ({', '.join(matched_ids) or 'default'}) but this hour's analyst capacity is used up." + (
            " facts: " + ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items()) if facts else "")
    return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids, "actions": actions,
            "balance_after": acc["available"], "facts": facts, "explanation": expl}


def _verdict(s: Session, rec: Rec) -> None:
    ref = rec.ev["ref_seq"]
    verdict = rec.ev["verdict"]
    if ref >= rec.seq:
        return
    target = s.events.get(ref)
    if target is None:
        return
    hold = s.holds.get(ref)
    if hold is not None and hold.open:
        hold.open = False
        if verdict == "FRAUD":
            s.accounts[hold.account]["available"] += hold.amount
        elif hold.internal_to is not None and hold.internal_to in s.accounts:
            s.accounts[hold.internal_to]["available"] += hold.amount
    if verdict == "FRAUD" and target.type == "TRANSFER":
        payee = target.ev.get("counterparty", {}).get("account_id")
        if payee is not None:
            s.confirmed_fraud_payees.add(payee)
