"""Strict-typed condition evaluation (Rule Language §1.3-1.4)."""
from __future__ import annotations

import unicodedata

from .features import MISSING


def jtype(v) -> str:
    if v is None or v is MISSING:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    return "obj"


def _same(a, b) -> bool:
    ta = jtype(a)
    return ta == jtype(b) and ta in ("bool", "num", "str") and a == b


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(op: str, fact, value) -> bool:
    if op == "is_missing":
        return fact is MISSING or fact is None
    if fact is MISSING or fact is None:
        return False
    tf = jtype(fact)
    if op == "eq":
        return _same(fact, value)
    if op == "neq":
        return tf == jtype(value) and tf in ("bool", "num", "str") and fact != value
    if op in ("gt", "gte", "lt", "lte"):
        if tf != "num" or jtype(value) != "num":
            return False
        if op == "gt":
            return fact > value
        if op == "gte":
            return fact >= value
        if op == "lt":
            return fact < value
        return fact <= value
    if op in ("in", "not_in"):
        if not isinstance(value, list) or tf not in ("bool", "num", "str"):
            return False
        hit = any(_same(fact, e) for e in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if tf != "str" or not isinstance(value, list):
            return False
        f = _norm(fact)
        return any(isinstance(e, str) and _norm(e) in f for e in value)
    return False


def eval_cond(cond: dict, get) -> bool:
    """`get(name)` returns the fact value or MISSING."""
    if "all" in cond:
        return all(eval_cond(c, get) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, get) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], get)
    return eval_leaf(cond.get("op"), get(cond.get("fact", "")), cond.get("value"))


def facts_read(cond: dict, out: list[str]) -> list[str]:
    if "all" in cond or "any" in cond:
        for c in cond.get("all", cond.get("any", [])):
            facts_read(c, out)
    elif "not" in cond:
        facts_read(cond["not"], out)
    else:
        f = cond.get("fact")
        if isinstance(f, str) and f not in out:
            out.append(f)
    return out
