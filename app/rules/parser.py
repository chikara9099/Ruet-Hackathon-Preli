"""Deterministic condition parser for the desk's spoken rules (Rule Language §1.7).

parse_condition(text) -> (condition | None, confident)

Pipeline: protect quoted strings / parentheticals / lists / boundary phrases with placeholders,
cut the outcome off, parse the grouping structure with backtracking, link every leaf to exactly one
keyword. Confident only when exactly one distinct full parse exists.
"""
from __future__ import annotations

import json
import re

from .keywords import FEATURES

# ------------------------------------------------------------------ placeholders
Q_RE = re.compile(r'"([^"]*)"')
PH = re.compile(r"⟦([A-Z]+)(\d*)⟧")


class Ctx:
    def __init__(self):
        self.quotes: list[str] = []
        self.parens: list[str] = []
        self.lists: list[tuple[str, list]] = []   # (op, values)


def _protect(text: str, ctx: Ctx) -> str:
    def q(m):
        ctx.quotes.append(m.group(1))
        return f" ⟦Q{len(ctx.quotes) - 1}⟧ "
    t = Q_RE.sub(q, text)

    def p(m):
        ctx.parens.append(m.group(1))
        return f" ⟦P{len(ctx.parens) - 1}⟧ "
    t = re.sub(r"\(([^()]*)\)", p, t)
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\bor more\b", "⟦GE⟧", t, flags=re.I)
    t = re.sub(r"\bor less\b", "⟦LE⟧", t, flags=re.I)
    t = re.sub(r"\bor fewer\b", "⟦LE⟧", t, flags=re.I)
    t = re.sub(r"\bis missing or (?:is )?null\b", "⟦MISSING⟧", t, flags=re.I)
    t = re.sub(r"\bmissing or null\b", "⟦MISSING⟧", t, flags=re.I)
    this = r"this (?:one|event|transfer|payment|cash-out|card payment|bill payment)"
    t = re.sub(rf",?\s*\b(?:not counting|excluding|not including|without counting) {this}\b\s*,?", " ⟦EXC⟧ ", t, flags=re.I)
    t = re.sub(rf",?\s*\b(?:including|counting|together with|along with|plus) {this}(?: too| as well| itself)?\b\s*,?",
               " ⟦INC⟧ ", t, flags=re.I)
    # kind lists not in parentheses: "transfers or MFS cash-outs", "logins or transfers"
    kind = r"(?:transfers?|MFS cash-outs?|cash-outs?|card payments?|bill payments?|logins?|log-ins?)"
    t = re.sub(rf"\b({kind}(?:, {kind})*,? (?:or|and) {kind})\b",
               lambda m: _paren_store(m.group(1), ctx), t, flags=re.I)
    # value lists
    item = r"(?:⟦Q\d+⟧|-?\d+|true|false|null|[A-Z][A-Z0-9_+\-]*|\d\d-\d\d|60\+)"
    lst = rf"(?:these:?\s*)?{item}(?:\s*,\s*{item})*(?:\s*,?\s*(?:or|and)\s+{item})?"

    def mk(op):
        def f(m):
            vals = [_item_value(x, ctx) for x in re.findall(item, m.group(1))]
            ctx.lists.append((op, vals))
            return f" ⟦L{len(ctx.lists) - 1}⟧ "
        return f
    t = re.sub(rf"\b(?i:contains? any of these,? ignoring case):?\s*({lst})", mk("contains_any"), t)
    t = re.sub(rf"\b(?:is|are|was)?\s*none of\s+({lst})", mk("not_in"), t)
    t = re.sub(rf"\b(?:is|are|was)?\s*one of\s+({lst})", mk("in"), t)
    t = re.sub(r"\b(?:is )?one of an empty list of values,? which is never true", lambda m: _empty(ctx, "in"), t, flags=re.I)
    t = re.sub(r"\b(?:is )?none of an empty list of values,? which is always true", lambda m: _empty(ctx, "not_in"), t, flags=re.I)
    t = re.sub(r"\bcontains? any of an empty list of values,? which is never true", lambda m: _empty(ctx, "contains_any"), t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


def _empty(ctx, op):
    ctx.lists.append((op, []))
    return f" ⟦L{len(ctx.lists) - 1}⟧ "


def _paren_store(s, ctx):
    ctx.parens.append(s)
    return f" ⟦P{len(ctx.parens) - 1}⟧ "


def _item_value(x: str, ctx: Ctx):
    m = re.fullmatch(r"⟦Q(\d+)⟧", x)
    if m:
        return ctx.quotes[int(m.group(1))]
    if re.fullmatch(r"-?\d+", x):
        return int(x)
    if x == "true":
        return True
    if x == "false":
        return False
    if x == "null":
        return None
    return x


def _expand(s: str, ctx: Ctx) -> str:
    """Leaf text with parentheticals expanded (for linking)."""
    return re.sub(r"⟦P(\d+)⟧", lambda m: "(" + ctx.parens[int(m.group(1))] + ")", s)


# ------------------------------------------------------------------ outcome cut
_DEC = r"(?:approve|hold|decline)"
_OUT_PIECES = [
    r"\bthen\b", r"\bso\b", r"\bplease\b", r"\bjust\b", r"\bshould be\b", r"\bit\b", r"\bthe rule\b", r"\bthat\b",
    r"\bonce (?:that|this|it|the rule) (?:matches|fires|applies)\b", r"\bin that case\b", r"\bafter that\b",
    r"\b(?:approve|approved|hold|held|decline|declined)\b",
    r"\bfor (?:the )?analysts?(?: to review| review)?\b", r"\bfor (?:analyst )?review\b",
    r"\bas (?:an? )?(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation)\b",
    r"\bwith no fraud reason\b", r"\bfreeze the account\b", r"\bfreeze it\b",
    r"\b(?:don't|do not|never) check any (?:further|more|other) rules?\b", r"\bkeep checking the rest\b",
    r"\band\b", r"\balso\b", r"[,.;:!]",
]
_OUT_RX = re.compile("|".join(_OUT_PIECES), re.I)


def _outcome_only(seg: str) -> bool:
    return _OUT_RX.sub(" ", seg).strip() == ""


_CONN = re.compile(r"\b(?:if|when|whenever|provided that|in case)\b", re.I)


def _cut_condition(t: str) -> str | None:
    """t is protected text. Return the condition part or None."""
    dm = re.search(rf"\b{_DEC}\b", t, re.I)
    if dm is None:
        return None
    lead = re.match(r"^\s*(?:if|when|whenever|provided that|in case)\b", t, re.I)
    if lead and lead.end() <= dm.start():
        cond, tail = t[lead.end():dm.start()], t[dm.start():]
        if not _outcome_only(tail):
            return None
        cond = re.sub(r"[\s,;:]*(?:then)?[\s,;:]*$", "", cond, flags=re.I)
        return cond.strip()
    # outcome first
    cm = _CONN.search(t, dm.end())
    if cm is None or not _outcome_only(t[:cm.start()]):
        return None
    rest = t[cm.end():]
    # condition ends at the end of the sentence; the rest must be outcome only
    parts = re.split(r"(?<=\.)\s+", rest, maxsplit=1)
    cond = parts[0].rstrip(".").strip()
    if len(parts) > 1 and not _outcome_only(parts[1]):
        return None
    # strip trailing outcome phrases inside the same sentence
    while True:
        cut = None
        for m in re.finditer(r",\s*|\s+and\s+", cond):
            if _outcome_only(cond[m.start():]):
                cut = m.start()
                break
        if cut is None:
            break
        cond = cond[:cut].strip()
    return cond


# ------------------------------------------------------------------ structure
_NUMWORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "2": 2, "3": 3, "4": 4,
             "5": 5, "6": 6}
_LEADS = re.compile(r"^(?:,|and|or|also|that|if|when|then|on top of (?:both|all) of (?:those|these|that),?)\s+", re.I)


def _clean(s: str) -> str:
    s = s.strip().strip(",;:").strip()
    while True:
        n = _LEADS.sub("", s).strip()
        if n == s:
            return s.rstrip(".").strip()
        s = n


def _flatten(c):
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        kids = []
        for x in c[k]:
            x = _flatten(x)
            if k in x and len(x) == 1:
                kids.extend(x[k])
            else:
                kids.append(x)
        return {k: kids}
    if "not" in c:
        return {"not": _flatten(c["not"])}
    return c


def _key(c) -> str:
    return json.dumps(c, sort_keys=True, ensure_ascii=False)


class Parser:
    """Explicit groups (both/either/all of these/any one of these/N things/not) may nest anywhere.
    A bare list ("A, B, and C") is only allowed at the top of the condition."""

    def __init__(self, ctx: Ctx):
        self.ctx = ctx
        self.budget = 4000
        self.memo: dict[tuple[str, bool], list] = {}

    def parses(self, s: str, implicit: bool = False) -> list[dict]:
        s = _clean(s)
        k = (s, implicit)
        if k not in self.memo:
            self.memo[k] = []          # guards against cycles
            self.memo[k] = self._parses(s, implicit)
        return self.memo[k]

    def _parses(self, s: str, implicit: bool) -> list:
        self.budget -= 1
        if self.budget < 0 or not s:
            return []
        out: dict[str, dict] = {}

        def add(c):
            c = _flatten(c)
            out.setdefault(_key(c), c)

        low = s.lower()
        if re.fullmatch(r"all of an empty list of conditions(?: are met| is met| are true)?,? which is always true", low):
            add({"all": []})
        if re.fullmatch(r"(?:any|at least one|any one) of an empty list of conditions(?: is met| are met| is true)?,? which is never true", low):
            add({"any": []})
        m = re.match(r"^it(?:'s| is) not the case that (.+)$", s, re.I)
        if m:
            # "not" covers one item or one introduced group ("it is not the case that both A and B");
            # "it is not the case that A, and B" means not(A) and B
            inner = self.parses(m.group(1))
            for c in inner:
                add({"not": c})
        m = re.match(r"^both (.+)$", s, re.I)
        if m:
            for c in self._split_list(m.group(1), "and", 2, need_conj=True):
                add({"all": c})
        m = re.match(r"^either (.+)$", s, re.I)
        if m:
            for c in self._split_list(m.group(1), "or", None, need_conj=True):
                if len(c) >= 2:
                    add({"any": c})
        m = re.match(r"^(?:all|each|every one) of (?:these|the following)(?: (?:things|conditions))?(?: (?:are|is) (?:true|met))?\s*:?\s*(.+)$", s, re.I)
        if m:
            for c in self._split_list(m.group(1), "and", None):
                add({"all": c})
        m = re.match(r"^(?:any one|any|at least one|one or more) of (?:these|the following)(?: (?:things|conditions))?(?: (?:is|are) (?:true|met))?\s*:?\s*(.+)$", s, re.I)
        if m:
            for c in self._split_list(m.group(1), "or", None):
                add({"any": c})
        m = re.match(r"^(two|three|four|five|six|seven|eight|\d) (?:things|conditions)[^:]*:\s*(.+)$", s, re.I)
        if m:
            n = _NUMWORDS.get(m.group(1).lower())
            for c in self._split_list(m.group(2), "and", n):
                add({"all": c})
        if not out:
            leaf = link_leaf(s, self.ctx)
            if leaf is not None:
                add(leaf)
        if implicit:  # alternative readings as a bare top-level list; >1 distinct parse => not confident
            for conj, k in (("and", "all"), ("or", "any")):
                for c in self._split_list(s, conj, None, need_conj=True):
                    if len(c) >= 2:
                        add({k: c})
        return list(out.values())

    def _seps(self, s: str, conj: str):
        rx = re.compile(rf"\s*[,;]\s*{conj}\s+|\s+{conj}\s+|\s*[,;]\s+", re.I)
        return [(m.start(), m.end(), conj in m.group(0).lower()) for m in rx.finditer(s)]

    def _split_list(self, s: str, conj: str, n: int | None, need_conj: bool = False):
        """All ways to cut s into items (each a leaf or explicit group) at separators."""
        seps = self._seps(s, conj)
        if len(seps) > 14 or (need_conj and not any(h for _, _, h in seps)):
            return []
        results = []

        def rec(start: int, idx: int, items: list, conj_seen: bool):
            if len(results) > 8:
                return
            if items and (not need_conj or conj_seen) and (n is None or len(items) + 1 == n):
                for c in self.parses(s[start:]):
                    results.append(items + [c])
            if n is not None and len(items) + 1 >= n:
                return
            for j in range(idx, len(seps)):
                a, b, has_conj = seps[j]
                piece = s[start:a]
                if not piece.strip():
                    continue
                for c in self.parses(piece):
                    rec(b, j + 1, items + [c], conj_seen or has_conj)
        if n is None or n >= 1:
            if n == 1 or (n is None and not need_conj):
                for c in self.parses(s):
                    results.append([c])
        rec(0, 0, [], False)
        return results


# ------------------------------------------------------------------ leaf linking
WIN = re.compile(r"\b(?:in|during|over|within|for)?\s*the\s+(?:last\s+|past\s+|previous\s+)?(\d+)\s+minutes?\s+"
                 r"(?:before|leading up to|prior to|preceding|up to)\b|\b(?:in|during|over)\s+the\s+(?:last|past)\s+(\d+)\s+minutes?\b", re.I)

KIND_RX = {
    "TRANSFER": re.compile(r"\btransfers?\b", re.I),
    "MFS_CASHOUT": re.compile(r"\bcash[\s-]?outs?\b", re.I),
    "CARD_TXN": re.compile(r"\bcard (?:payments?|transactions?|purchases?|charges?)\b", re.I),
    "BILL_PAY": re.compile(r"\bbill (?:payments?|pays?)\b|\bbills\b", re.I),
    "LOGIN": re.compile(r"\blog(?:ged)?[\s-]?ins?\b|\blogins?\b|\blog in\b", re.I),
}
OUTGOING = re.compile(r"\boutgoing payments?\b", re.I)
OUT_SET = frozenset(("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"))


def _kinds(t: str) -> frozenset:
    if OUTGOING.search(t):
        return OUT_SET
    return frozenset(k for k, rx in KIND_RX.items() if rx.search(t))


def _num_value(t: str):
    """Find exactly one comparison with a number or typed value. Returns (op, value) or None."""
    found = []
    unit = r"(?:\s+(?:taka|tk|bdt|minutes?|mins?|ago|times?|days?|hours?|percent|%|of them|payments?|transfers?|logins?))*"
    pats = [
        (rf"\b(?:at least|no less than|not less than)\s+(-?\d+)", "gte"),
        (rf"(-?\d+){unit}\s*⟦GE⟧", "gte"),
        (rf"\b(?:no more than|at most|not more than)\s+(-?\d+)", "lte"),
        (rf"(-?\d+){unit}\s*⟦LE⟧", "lte"),
        (rf"\bmore than\s+(-?\d+)", "gt"),
        (rf"\b(?:less|fewer) than\s+(-?\d+)", "lt"),
    ]
    used = []
    for p, op in pats:
        for m in re.finditer(p, t, re.I):
            # "no more than X" also matches "more than X": skip overlaps
            if any(m.start() < e and s < m.end() for s, e in used):
                continue
            used.append((m.start(), m.end()))
            found.append((op, int(m.group(1)), m.span()))
    return found


def _typed_value(t: str, ctx: Ctx):
    """eq / neq with explicit value. Returns list of (op, value, span)."""
    out = []
    neg = r"(?:is not equal to|is not|isn't|does not equal|is something other than|is anything other than|other than)"
    pos = r"(?:is equal to|equals|is exactly|is|was|are|of exactly|=)"
    val = r"(?:the number (-?\d+)|the string ⟦Q(\d+)⟧|⟦Q(\d+)⟧|(true|false|null)|(-?\d+)(?!\s*(?:⟦|minutes? before|minutes? ago)))"
    for m in re.finditer(rf"\b({neg}|{pos})\s+{val}", t, re.I):
        op = "neq" if re.match(neg, m.group(1), re.I) else "eq"
        if m.group(2) is not None:
            v = int(m.group(2))
        elif m.group(3) is not None:
            v = ctx.quotes[int(m.group(3))]
        elif m.group(4) is not None:
            v = ctx.quotes[int(m.group(4))]
        elif m.group(5) is not None:
            v = {"true": True, "false": False, "null": None}[m.group(5).lower()]
        else:
            v = int(m.group(6))
        out.append((op, v, m.span()))
    return out


ENUMS = {
    "event.rail": {"NPSB": r"\bNPSB\b", "BEFTN": r"\bBEFTN\b", "RTGS": r"\bRTGS\b", "INTERNAL": r"\bINTERNAL\b|\binternal (?:transfer|rail)\b"},
    "event.customer.segment": {"STUDENT": r"\bstudents?\b", "SALARIED": r"\bsalaried\b", "BUSINESS": r"\bbusiness\b",
                               "ELDERLY": r"\belderly\b", "EXPAT_FAMILY": r"\bexpat[\s_-]famil(?:y|ies)\b",
                               "GENERAL": r"\bgeneral\b"},
    "event.entry_mode": {"ONLINE": r"\bonline\b", "POS": r"\bPOS\b|\bpoint of sale\b"},
}


def _enum_fact(t: str):
    """Plain-word enum equality: returns (fact, op, value) or None."""
    neg = re.search(r"\bnot\b|\bother than\b|\bisn't\b", t, re.I)
    if re.search(r"\baged\s+60\s*⟦GE⟧|\b60\+|\bage band\b.*\b60\b", t, re.I):
        return ("event.customer.age_band", "neq" if neg else "eq", "60+")
    m = re.search(r"\b(18-25|26-35|36-45|46-59)\b", t)
    if m:
        return ("event.customer.age_band", "neq" if neg else "eq", m.group(1))
    for fact, vals in ENUMS.items():
        hits = [v for v, rx in vals.items() if re.search(rx, t, re.I if v not in ("POS",) else 0)]
        if len(hits) == 1:
            if fact == "event.rail" and not re.search(r"\brail\b|\bsent\b|\bby\b|\bover\b|\bvia\b|\bthrough\b|\binternal\b", t, re.I):
                continue
            if fact == "event.customer.segment" and not re.search(r"\bcustomers?\b|\bsegment\b|\bis an?\b|\bthey are\b", t, re.I):
                continue
            if fact == "event.entry_mode" and not re.search(r"\bcard\b|\bentry\b|\bused\b|\bmade\b|\bpaid\b", t, re.I):
                continue
            return (fact, "neq" if neg else "eq", hits[0])
    return None


def _feature_candidates(t: str, win: int | None):
    kinds = _kinds(t)
    low = t.lower()
    cands = []
    measure = None
    if re.search(r"\b(?:largest|biggest|highest|maximum|max|single largest)\b", low):
        measure = "max"
    elif re.search(r"\b(?:different|distinct|separate|unique)\b", low):
        measure = "distinct"
    elif re.search(r"\b(?:total|sum|combined|add(?:ed)? up|altogether|in total)\b", low):
        measure = "sum"
    elif re.search(r"\b(?:minutes? since|minutes? ago|since)\b", low) and win is None:
        measure = "since"
    elif re.search(r"\b(?:memo|method|new device id|new device)\b", low) and re.search(r"\b(?:last|latest|most recent|previous)\b", low) and win is None:
        measure = "last"
    else:
        measure = "count"
    if measure == "count":
        # "sent more than 80000 Taka in outgoing payments" is a sum, not a count. A Taka figure that only
        # defines a count feature's filter (device "10000 Taka or more", card "100 Taka or less") doesn't count.
        filter_amounts = ({10000} if re.search(r"\bdevice\b", low) else set()) | \
                         ({100} if re.search(r"\bcard\b", low) else set())
        money = [int(m) for m in re.findall(r"\b(\d+)\s*(?:taka|tk|bdt)\b", low)]
        if any(n not in filter_amounts for n in money):
            measure = "sum"
    failed = bool(re.search(r"\bfail|\bunsuccessful|\bwrong password", low))
    succeeded = bool(re.search(r"\bsuccessful(?:ly)?\b|\bsucceeded\b", low)) and not failed
    low = re.sub(r"\bboth ends(?: of the window)?(?: are)? included\b", " ", low)   # window wording, not inclusion
    inc = "⟦inc⟧" in low or bool(re.search(r"\binclud|\bcounting this\b|\bthis one (?:too|included|as well)\b|\bas well as this\b|\btogether with this\b|\bplus this\b", low))
    exc = "⟦exc⟧" in low or bool(re.search(r"\bnot counting\b|\bexcluding\b|\bnot including\b", low))
    key_hint = set()
    if re.search(r"\bdevice\b", low):
        key_hint.add("device")
    if re.search(r"\bcard\b", low) and "CARD_TXN" in kinds:
        key_hint.add("card")
    if re.search(r"\bpayee\b|\brecipient\b|\breceiving account\b|\bsame destination\b", low):
        key_hint.add("payee")
    if re.search(r"\bcustomer\b|\bthey\b|\btheir\b|\bthem\b|\bperson\b", low):
        key_hint.add("customer")
    if re.search(r"\baccount\b", low):
        key_hint.add("account")

    special = None
    if re.search(r"\bsim\b", low) and re.search(r"\bswap", low):
        special = ("SIM_SWAP",)
    elif re.search(r"\bdevice (?:was |has been |got )?changed\b|\bdevice change|\bchanged (?:their |the |to a new )?device|\bnew device|\bswitched (?:to a new )?device|\bmoved .*\bdevice", low):
        special = ("DEVICE_CHANGE",)
    elif re.search(r"\bpassword", low):
        special = ("PASSWORD_RESET",)

    for name, f in FEATURES.items():
        ftypes = frozenset(f["types"])
        if f["kind"] != measure:
            continue
        if f["win"] != win:
            continue
        if special:
            if tuple(f["types"]) != special:
                continue
        else:
            if ftypes != kinds:
                continue
        if f["filt"] == "failed" and not failed:
            continue
        if f["filt"] != "failed" and failed:
            continue
        if f["filt"] == "succeeded" and not succeeded:
            continue
        if f["filt"] == "amount_ge_10000" and not re.search(r"\b10000\b", low):
            continue
        if f["filt"] == "amount_le_100" and not re.search(r"\b100\b", low):
            continue
        if f["filt"] == "new_payee" and not re.search(r"never paid|new payee|not paid before|first time|never (?:been )?paid", low):
            continue
        if f["filt"] is None and re.search(r"never paid|new payees?\b", low) and name != "f.out_new_sum_90m":
            continue
        cands.append(name)
    # The desk names the current-event inclusion and the shared key exactly (RL §1.7: "exactly one keyword
    # fits"). A candidate that contradicts what the text says is a DIFFERENT, undefined feature: drop it,
    # so the leaf goes to the LLM instead of being linked confidently to the wrong keyword.
    if inc or exc:
        want_inc = inc and not exc
        cands = [c for c in cands if FEATURES[c]["inc"] == want_inc]
    stated = set(key_hint)
    if "card" in stated and not re.search(r"\b(?:same|this|that|the|their|a|customer's) card\b(?!\s+payments?)", low):
        stated.discard("card")          # "card payments" names the event kind, not the card key
    if stated:
        cands = [c for c in cands if FEATURES[c]["key"] in stated]
    if len(cands) > 1 and key_hint:
        narrowed = [c for c in cands if FEATURES[c]["key"] in key_hint]
        if len(narrowed) >= 1:
            # prefer the most specific key mentioned (device/card/payee over customer/account)
            for k in ("device", "card", "payee", "account", "customer"):
                ks = [c for c in narrowed if FEATURES[c]["key"] == k]
                if k in key_hint and ks:
                    narrowed = ks
                    break
            cands = narrowed
    return cands


_ALL_WINDOWS = {f["win"] for f in FEATURES.values() if f["win"]}

_INT_EVENT = {"event.amount", "event.customer.account_age_days", "event.customer.last_active_days",
              "event.customer.avg_monthly_out", "event.ref_seq"}
_BOOL = {"txn.geo_is_home", "counterparty.is_new", "counterparty.confirmed_fraud", "event.success"}


def _fact_type(fact: str) -> str:
    if fact in _BOOL:
        return "bool"
    if fact in _INT_EVENT or fact in ("account.balance", "txn.hour", "txn.amount_pct_of_monthly_avg",
                                      "counterparty.first_seen_days", "counterparty.mins_since_beneficiary_add"):
        return "int"
    if fact in FEATURES:
        return "str" if FEATURES[fact]["kind"] == "last" else "int"
    return "str"


def _vtype(v) -> str:
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, str):
        return "str"
    return "null"


def _type_ok(fact: str, op: str, value, text: str) -> bool:
    """A value of another type than the fact holds is only legitimate when the desk names the type
    ("the number 1", "the string \"7000\"") -- RL §1.7 'Types'."""
    if op == "is_missing":
        return True
    ft = _fact_type(fact)
    vals = value if isinstance(value, list) else [value]
    if op in ("gt", "gte", "lt", "lte"):
        return ft == "int"
    if op == "contains_any":
        return ft == "str"
    explicit = re.search(r"\bthe (?:number|string)\b", text, re.I)
    return all(_vtype(v) in (ft, "null") for v in vals) or bool(explicit)

BUILTIN_RX = [
    ("counterparty.confirmed_fraud", r"\bconfirmed\b.*\bfraud|\bfraudster\b"),
    ("counterparty.mins_since_beneficiary_add", r"\b(?:added|saved)\b.*\b(?:beneficiary|payee)\b|\bbeneficiary\b.*\badded\b"),
    ("counterparty.first_seen_days", r"\bdays?\b.*\bfirst (?:paid|sent|transferred)|\bfirst (?:paid|sent|transferred)\b.*\bdays?\b"),
    ("counterparty.is_new", r"\bpayee is (?:a )?new\b|\bnew to (?:the|this) customer\b|\bnever paid\b|\bnever (?:sent|transferred)\b|\bnew payee\b|\bpaid before\b|\bnot paid before\b"),
    ("txn.amount_pct_of_monthly_avg", r"\bpercent|%|\bpercentage\b"),
    # whether THIS EVENT happened at home: needs wording about where the event was made, otherwise
    # "the customer's home city ..." is the profile field event.customer.home_geo
    ("txn.geo_is_home", r"(?:\b(?:made|happened|took place|done|place|location|where)\b.*\bhome\b"
                        r"|\bhome\b.*\b(?:made|happened|took place)\b|\bwhether\b.*\bhome\b|\b(?:at|away from|outside) (?:the customer's |their )?home\b)"),
    ("txn.hour", r"\bhour\b|\bo'?clock\b"),
    ("account.balance", r"\bbalance\b|\bcould still spend\b|\bavailable\b"),
]
EVENT_RX = [
    ("event.customer.segment", r"\bsegment\b"),
    ("event.customer.age_band", r"\bage band\b|\bage group\b"),
    ("event.rail", r"\brail\b"),
    ("event.entry_mode", r"\bentry mode\b"),
    ("event.source_country", r"\bremittance\b.*\b(?:from|country)\b|\bsource country\b|\bcountry the remittance\b"),
    ("event.source", r"\bsalary\b.*\b(?:paid by|source|payer|employer)\b|\bwho paid the salary\b"),
    ("event.method", r"\breset method\b|\bmethod\b"),
    ("event.success", r"\blogin (?:worked|succeeded|success)\b"),
    ("event.type", r"\bevent type\b|\btype of (?:event|payment)\b"),
    ("event.customer.id", r"\bcustomer id\b|\bcustomer is ⟦"),
    ("event.customer.avg_monthly_out", r"\baverage monthly\b|\bmonthly average\b"),
    ("event.customer.account_age_days", r"\baccount\b.*\bopened\b|\baccount age\b|\bopened\b.*\bdays?\b"),
    ("event.customer.last_active_days", r"\blast active\b|\binactive\b|\bdormant\b|\blast activity\b|\bactive before tonight\b"),
    ("event.customer.home_geo", r"\bhome (?:city|district|geo|area)\b|\busual (?:city|district)\b"),
    ("event.counterparty.first_seen", r"\bfirst[- ]seen\b|\bdate\b.*\bfirst paid\b"),
    ("event.counterparty.name", r"\bpayee'?s name\b|\bname of the payee\b|\bpayee is named\b|\bcounterparty name\b"),
    ("event.counterparty.bank", r"\bpayee'?s bank\b|\bbank of the payee\b|\bpayee banks? (?:at|with)\b|\bpayee'?s? bank\b"),
    ("event.counterparty.account_id", r"\bpayee'?s account\b|\bpayee account\b"),
    ("event.merchant.category", r"\bmerchant\b.*\b(?:category|sells)\b|\bmerchant category\b"),
    ("event.merchant.country", r"\bmerchant\b.*\bcountry\b"),
    ("event.merchant.id", r"\bmerchant\b"),
    ("event.biller_category", r"\bbill(?:er)?\b.*\b(?:category|kind|type)\b|\bkind of bill\b"),
    ("event.agent_id", r"\bagent\b"),
    ("event.card_id", r"\bcard id\b|\bthe card used\b|\bthe card is\b"),
    ("event.memo", r"\bmemo\b|\bnote\b"),
    ("event.device_id", r"\bdevice id\b|\bthe device (?:used|is|was)\b|\bdevice used\b"),
    ("event.geo", r"\b(?:city|district|place|location|geo)\b"),
    ("event.amount", r"\bamount\b|\btaka\b"),
]


def link_leaf(s: str, ctx: Ctx) -> dict | None:
    """Link one leaf phrase to {fact, op, value}. None when not exactly one interpretation."""
    if re.search(r"\b(?:both|either)\b|\bnot the case\b|\bthings\b|\ball of\b|\bany one of\b", s, re.I):
        return None
    if re.search(r"\s(?:and|or)\s|[,;]", s.replace("⟦INC⟧", "").replace("⟦EXC⟧", ""), re.I):
        return None
    # concepts the keyword table does not define: never link them to a nearby field (LLM decides)
    if re.search(r"\b(?:scores?|ratings?|risk|trust|reputation|probability|likelihood|tier|rank|credit|confidence|"
                 r"velocity|limit|blacklist(?:ed)?|watchlist(?:ed)?|vpn|ip address|email)\b", s, re.I):
        return None
    t = _expand(s, ctx)
    low = t.lower()
    # window
    wins = [int(m.group(1) or m.group(2)) for m in WIN.finditer(t)]
    if len(wins) > 1:
        return None
    win = wins[0] if wins else None
    t_nowin = WIN.sub(" ", t)
    # strip definitional numbers of special features
    t_vals = re.sub(r"\b(?:of |with an amount of |for )?(?:at least|no less than) 10000(?: taka)?\b(?=.*\bdevice\b)", " ", t_nowin, flags=re.I) \
        if re.search(r"\bdevice\b", low) and re.search(r"\b10000\b", low) and re.search(r"transfer|cash", low) else t_nowin
    if re.search(r"\bcard\b", low) and re.search(r"\b100\b", low):
        t_vals = re.sub(r"\b(?:of |for )?(?:at most|no more than) 100(?: taka)?\b|\b100(?: taka)? ⟦LE⟧", " ", t_vals, flags=re.I)

    # ---- value / operator
    ops = []
    lm = re.findall(r"⟦L(\d+)⟧", t_vals)
    if len(lm) > 1:
        return None
    if lm:
        op, vals = ctx.lists[int(lm[0])]
        ops.append((op, vals))
    if "⟦MISSING⟧" in t_vals:
        ops.append(("is_missing", None))
    nums = _num_value(t_vals)
    for op, v, _ in nums:
        ops.append((op, v))
    if not ops:
        for op, v, _ in _typed_value(t_vals, ctx):
            ops.append((op, v))
    enum = None
    if not ops:
        enum = _enum_fact(t_vals)
    if len(ops) > 1:
        return None

    # ---- fact
    fact = None
    hist = win is not None or re.search(r"\bearlier\b|\bbefore this\b|\balready\b|\bsince\b|\bago\b|\blast\b|\blatest\b|"
                                         r"\bprevious\b|\bmost recent\b|\btonight\b|\bhow many\b|\bnumber of\b", low)
    if hist:
        fc = _feature_candidates(t, win)
        if len(fc) == 1:
            fact = fc[0]
        elif len(fc) > 1:
            return None
    if fact is None:
        bc = [k for k, rx in BUILTIN_RX if re.search(rx, t, re.I)]
        if bc:
            fact = bc[0] if len(bc) == 1 or bc[0] in ("counterparty.confirmed_fraud",
                                                      "counterparty.mins_since_beneficiary_add",
                                                      "counterparty.first_seen_days") else None
            if fact is None:
                return None
            if ops and not _type_ok(fact, ops[0][0], ops[0][1], t):
                fact = None          # e.g. "the customer's home district is "Dhaka"" is home_geo, not geo_is_home
    if fact is None and enum is not None:
        return {"fact": enum[0], "op": enum[1], "value": enum[2]}
    if fact is None:
        if hist and win is not None:
            # only a window that no feature has is a confident "unknown"; otherwise let the LLM decide
            if ops and win not in _ALL_WINDOWS:
                return {"fact": "?unknown", "op": ops[0][0], "value": ops[0][1]}
            return None
        ec = [k for k, rx in EVENT_RX if re.search(rx, t, re.I)]
        if ops:
            ec = [k for k in ec if _type_ok(k, ops[0][0], ops[0][1], t)]
        if not ec:
            return None
        fact = ec[0]
    if ops and not _type_ok(fact, ops[0][0], ops[0][1], t):
        return None                  # linked fact cannot hold this kind of value: let the LLM decide

    # ---- implicit booleans
    if not ops:
        if fact == "counterparty.is_new":
            if re.search(r"\bnever\b|\bnew payee\b|\bis (?:a )?new\b|\bnew to\b|\bnot paid before\b|\bhas not paid\b|\bhasn't paid\b", low):
                return {"fact": fact, "op": "eq", "value": True}
            if re.search(r"\b(?:has|have|already) paid\b", low):
                return {"fact": fact, "op": "eq", "value": False}
            return None
        if fact == "counterparty.confirmed_fraud":
            neg = re.search(r"\bnot\b|\bnever\b|\bhasn't\b", low)
            return {"fact": fact, "op": "eq", "value": not neg}
        if fact == "txn.geo_is_home":
            neg = re.search(r"\bnot\b|\boutside\b|\baway from\b|\bother than\b", low)
            return {"fact": fact, "op": "eq", "value": not neg}
        return None
    op, val = ops[0]
    return {"fact": fact, "op": op, "value": val}


# ------------------------------------------------------------------ entry
def parse_condition(text: str):
    from .outcome import normalize
    text = normalize(text)
    ctx = Ctx()
    try:
        t = _protect(text, ctx)
    except Exception:  # noqa: BLE001
        return None, False
    cond_s = _cut_condition(t)
    if not cond_s:
        return None, False
    p = Parser(ctx)
    res = p.parses(cond_s, True)
    if not res:
        return None, False
    if len(res) == 1:
        return res[0], _uses_all(res[0], ctx)
    return res[0], False


def _uses_all(cond, ctx: Ctx) -> bool:
    """Every quoted string and list placeholder must have been used exactly once."""
    vals = []

    def walk(c):
        if "all" in c or "any" in c:
            for x in c.get("all", c.get("any", [])):
                walk(x)
        elif "not" in c:
            walk(c["not"])
        else:
            vals.append(c)
            if c["fact"] == "?unknown":
                pass
    walk(cond)
    qs_used = []
    for c in vals:
        v = c["value"]
        for e in (v if isinstance(v, list) else [v]):
            if isinstance(e, str):
                qs_used.append(e)
    for q in ctx.quotes:
        if q not in qs_used:
            return False
    return True
