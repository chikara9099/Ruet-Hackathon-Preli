"""Facts: event.* fields, built-in facts and features (Rule Language §1.5-1.6).

`FactContext.get(name)` returns (present: bool, value). Values are computed lazily and memoised.
History entries are `Rec` objects for every valid processed event of the night, in seq order.
"""
from __future__ import annotations

from dataclasses import dataclass

from .rules.keywords import BUILTINS, FEATURES, MONEY_OUT_TYPES
from .timeutil import dhaka_date, dhaka_hour, parse_date

MISSING = object()


@dataclass(slots=True)
class Rec:
    seq: int
    type: str
    t: int            # epoch seconds of ts
    ev: dict


def get_path(ev: dict, path: str):
    """Dotted path lookup. MISSING when absent or null."""
    cur = ev
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


def _key_value(ev: dict, key: str):
    if key == "account":
        return get_path(ev, "account_id")
    if key == "customer":
        return get_path(ev, "customer.id")
    if key == "card":
        return get_path(ev, "card_id")
    if key == "device":
        return get_path(ev, "device_id")
    if key == "payee":
        return get_path(ev, "counterparty.account_id")
    raise KeyError(key)


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _filter_ok(filt: str | None, ev: dict) -> bool:
    if filt is None:
        return True
    if filt == "failed":
        return ev.get("success") is False
    if filt == "succeeded":
        return ev.get("success") is True
    if filt == "amount_ge_10000":
        a = ev.get("amount")
        return _is_int(a) and a >= 10000
    if filt == "amount_le_100":
        a = ev.get("amount")
        return _is_int(a) and a <= 100
    if filt == "new_payee":
        return get_path(ev, "counterparty.first_seen") is MISSING
    raise KeyError(filt)


def _typed(v):
    """Distinct-count identity: values of different JSON types differ."""
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (int, float)):
        return ("n", v)
    if isinstance(v, str):
        return ("s", v)
    return ("o", repr(v))


def compute_feature(name: str, history: list[Rec], cur: Rec):
    spec = FEATURES[name]
    kv = _key_value(cur.ev, spec["key"])
    if kv is MISSING:
        return MISSING
    types = spec["types"]
    win = spec["win"]
    lo = cur.t - win * 60 if win is not None else None

    def qualifies(r: Rec) -> bool:
        if r.type not in types:
            return False
        if lo is not None and not (lo <= r.t <= cur.t):
            return False
        rk = _key_value(r.ev, spec["key"])
        if rk is MISSING or _typed(rk) != _typed(kv):
            return False
        return _filter_ok(spec["filt"], r.ev)

    kind = spec["kind"]
    if kind in ("last", "since"):
        for r in reversed(history):
            if qualifies(r):
                if kind == "since":
                    return (cur.t - r.t) // 60
                v = get_path(r.ev, spec["field"])
                return v
        return MISSING

    recs = [r for r in history if qualifies(r)]
    if spec["inc"] and qualifies(cur):
        recs.append(cur)
    if kind == "count":
        return len(recs)
    if kind == "sum":
        return sum(r.ev["amount"] for r in recs if _is_int(r.ev.get("amount")))
    if kind == "max":
        vals = [r.ev["amount"] for r in recs if _is_int(r.ev.get("amount"))]
        return max(vals) if vals else MISSING
    if kind == "distinct":
        vals = {_typed(v) for v in (get_path(r.ev, spec["field"]) for r in recs) if v is not MISSING}
        return len(vals)
    raise KeyError(kind)


class FactContext:
    """Everything a rule may read for one money-out event."""

    def __init__(self, session, cur: Rec, balance_before: int):
        self.s = session
        self.cur = cur
        self.balance_before = balance_before
        self._memo: dict[str, object] = {}

    def get(self, name: str):
        if name in self._memo:
            return self._memo[name]
        v = self._compute(name)
        self._memo[name] = v
        return v

    def _compute(self, name: str):
        ev = self.cur.ev
        if name.startswith("event."):
            return get_path(ev, name[len("event."):])
        if name in FEATURES:
            return compute_feature(name, self.s.history, self.cur)
        if name in BUILTINS:
            return self._builtin(name)
        return MISSING

    def _builtin(self, name: str):
        ev, typ = self.cur.ev, self.cur.type
        money_out = typ in MONEY_OUT_TYPES
        if name == "account.balance":
            return self.balance_before if money_out else MISSING
        if name == "txn.hour":
            return dhaka_hour(self.cur.t) if money_out else MISSING
        if name == "txn.geo_is_home":
            geo = get_path(ev, "geo")
            if not money_out or geo is MISSING:
                return MISSING
            return geo == get_path(ev, "customer.home_geo")
        if name == "txn.amount_pct_of_monthly_avg":
            amt = ev.get("amount")
            avg = get_path(ev, "customer.avg_monthly_out")
            if not money_out or not _is_int(amt) or not _is_int(avg):
                return MISSING
            return (amt * 100) // max(1, avg)
        if typ != "TRANSFER":
            return MISSING
        if name == "counterparty.is_new":
            return get_path(ev, "counterparty.first_seen") is MISSING
        if name == "counterparty.first_seen_days":
            fs = parse_date(get_path(ev, "counterparty.first_seen"))
            if fs is None:
                return MISSING
            return (dhaka_date(self.cur.t) - fs).days
        if name == "counterparty.confirmed_fraud":
            payee = get_path(ev, "counterparty.account_id")
            return payee is not MISSING and payee in self.s.confirmed_fraud_payees
        if name == "counterparty.mins_since_beneficiary_add":
            payee = get_path(ev, "counterparty.account_id")
            cust = get_path(ev, "customer.id")
            if payee is MISSING or cust is MISSING:
                return MISSING
            for r in reversed(self.s.history):
                if (r.type == "BENEFICIARY_ADD" and get_path(r.ev, "customer.id") == cust
                        and get_path(r.ev, "beneficiary.account_id") == payee):
                    return (self.cur.t - r.t) // 60
            return MISSING
        return MISSING
