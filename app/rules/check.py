"""Validation and canonicalisation of a compiled rule (whitelist + cross-checks with the text)."""
from __future__ import annotations

import json
import re

from .keywords import ALL_KEYWORDS, DECISIONS, OPS, REASONS, UNKNOWN_FACT

_NUM = re.compile(r"(?<![\w])(?<!\d\.)-?\d+(?!\w)(?!\.\d)")   # a sentence-final "40000." counts; "1.5" does not
_Q = re.compile(r'"([^"]*)"')


def _scalar(v) -> bool:
    return v is None or isinstance(v, (bool, int, str)) and not isinstance(v, float)


class BadRule(Exception):
    pass


def clean_cond(c, depth: int = 0) -> dict:
    """Return a canonical condition or raise BadRule. Unknown facts -> UNKNOWN_FACT."""
    if depth > 8 or not isinstance(c, dict):
        raise BadRule("not a condition")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        kids = c[k]
        if not isinstance(kids, list):
            raise BadRule("group not list")
        return {k: [clean_cond(x, depth + 1) for x in kids]}
    if "not" in c:
        return {"not": clean_cond(c["not"], depth + 1)}
    fact, op = c.get("fact"), c.get("op")
    if not isinstance(fact, str) or op not in OPS:
        raise BadRule(f"bad leaf {c}")
    if fact not in ALL_KEYWORDS:
        fact = UNKNOWN_FACT
    v = c.get("value")
    if op in ("gt", "gte", "lt", "lte"):
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        if not (isinstance(v, int) and not isinstance(v, bool)):
            raise BadRule("numeric op needs int")
    elif op in ("in", "not_in"):
        if not isinstance(v, list) or not all(_scalar(e) for e in v):
            raise BadRule("list op needs list")
    elif op == "contains_any":
        if not isinstance(v, list) or not all(isinstance(e, str) for e in v):
            raise BadRule("contains_any needs list of strings")
    elif op == "is_missing":
        v = None
    else:
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        if not _scalar(v):
            raise BadRule("eq/neq needs scalar")
    return {"fact": fact, "op": op, "value": v}


def clean_rule(r: dict) -> dict:
    if not isinstance(r, dict):
        raise BadRule("rule not object")
    then = r.get("then") or {}
    d, rc = then.get("decision"), then.get("reason")
    if d not in DECISIONS or rc not in REASONS:
        raise BadRule("bad outcome")
    stop = r.get("stop")
    if not isinstance(stop, bool):
        raise BadRule("bad stop")
    freeze = bool(then.get("freeze")) and d == "DECLINE"
    return {"when": clean_cond(r.get("when")), "then": {"decision": d, "reason": rc, "freeze": freeze},
            "stop": stop}


def canon(r: dict) -> str:
    return json.dumps(r, sort_keys=True, ensure_ascii=False)


def _values(c, nums: list, strs: list):
    if "all" in c or "any" in c:
        for x in c.get("all", c.get("any", [])):
            _values(x, nums, strs)
    elif "not" in c:
        _values(c["not"], nums, strs)
    else:
        v = c["value"]
        for e in (v if isinstance(v, list) else [v]):
            if isinstance(e, bool) or e is None:
                continue
            if isinstance(e, int):
                nums.append(e)
            elif isinstance(e, str):
                strs.append(e)


def text_score(rule: dict, text: str) -> tuple[bool, int]:
    """(consistent, coverage). Consistent = every numeric value appears in the text and every quoted
    string of the text is used as a string value (and vice versa for strings that look quoted)."""
    nums, strs = [], []
    _values(rule["when"], nums, strs)
    quoted = _Q.findall(text)
    unq = _Q.sub(" ", text)
    text_nums = [int(x) for x in _NUM.findall(unq)]
    ok = True
    for n in nums:
        if n not in text_nums and str(n) not in quoted:
            ok = False
    for q in quoted:
        if q not in strs and not (q.lstrip("-").isdigit() and int(q) in nums):
            ok = False
    for s in strs:
        if s not in quoted and s.lower() not in text.lower() and s.replace("_", " ").lower() not in text.lower():
            # enum said in plain words ("elderly" for ELDERLY) is allowed; anything else is suspicious
            if not s.isupper() and s not in ("18-25", "26-35", "36-45", "46-59", "60+"):
                ok = False
    return ok, len(nums) + len(strs)
