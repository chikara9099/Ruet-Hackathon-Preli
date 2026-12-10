"""Request validation -> (status, error_code) per Problem Statement §8.4."""
from __future__ import annotations

from .rules.keywords import EVENT_TYPES, MONEY_IN_TYPES, MONEY_OUT_TYPES
from .timeutil import parse_date, parse_ts


class Invalid(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


# ---- checkers: return True when valid ----
def STR(v):
    return isinstance(v, str)


def INT(v):
    return _is_int(v)


def NONNEG(v):
    return _is_int(v) and v >= 0


def POS(v):
    return _is_int(v) and v > 0


def BOOL(v):
    return isinstance(v, bool)


def TS(v):
    return parse_ts(v) is not None


def ENUM(*vals):
    return lambda v: isinstance(v, str) and v in vals


def OBJ(v):
    return isinstance(v, dict)


SEGMENTS = ENUM("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL")
AGE_BANDS = ENUM("18-25", "26-35", "36-45", "46-59", "60+")
RAILS = ENUM("NPSB", "BEFTN", "RTGS", "INTERNAL")

CUSTOMER = {
    "id": STR, "segment": SEGMENTS, "age_band": AGE_BANDS, "account_age_days": NONNEG,
    "last_active_days": NONNEG, "avg_monthly_out": NONNEG, "home_geo": STR,
}
COUNTERPARTY = {"account_id": STR, "bank": STR, "name": STR}  # first_seen handled specially
BENEFICIARY = {"account_id": STR, "bank": STR, "name": STR}
MERCHANT = {"id": STR, "category": STR, "country": STR}

MONEY = {"customer": CUSTOMER, "account_id": STR, "amount": POS}

SCHEMA: dict[str, dict] = {
    "ANALYST_VERDICT": {"ref_seq": POS, "verdict": ENUM("FRAUD", "LEGIT")},
    "BENEFICIARY_ADD": {"customer": CUSTOMER, "beneficiary": BENEFICIARY},
    "BILL_PAY": {**MONEY, "biller_category": STR},
    "CARD_TXN": {**MONEY, "card_id": STR, "merchant": MERCHANT, "entry_mode": ENUM("ONLINE", "POS")},
    "DEVICE_CHANGE": {"customer": CUSTOMER, "old_device_id": STR, "new_device_id": STR},
    "LOGIN": {"customer": CUSTOMER, "device_id": STR, "geo": STR, "success": BOOL},
    "MFS_CASHOUT": {**MONEY, "agent_id": STR, "geo": STR},
    "PASSWORD_RESET": {"customer": CUSTOMER, "device_id": STR, "method": STR},
    "REMITTANCE_IN": {**MONEY, "source_country": STR},
    "RULES_UPDATE": {"rules": OBJ},
    "SALARY_CREDIT": {**MONEY, "source": STR},
    "SESSION_END": {},
    "SESSION_START": {"config": OBJ},
    "SIM_SWAP": {"customer": CUSTOMER},
    "TRANSFER": {**MONEY, "rail": RAILS, "device_id": STR, "geo": STR, "counterparty": COUNTERPARTY},
}
OPTIONAL_STR = {"MFS_CASHOUT": ("memo",), "TRANSFER": ("memo",)}

CONFIG = {"night_start": TS, "night_end": TS, "hold_capacity_per_hour": NONNEG,
          "gap_timeout_ms": NONNEG, "accounts": None, "rules": OBJ}
ACCOUNT = {"account_id": STR, "customer_id": STR, "balance": NONNEG}


def _check_fields(obj: dict, schema: dict):
    for name, chk in schema.items():
        if name not in obj or obj[name] is None:
            raise Invalid("MISSING_FIELD")
        v = obj[name]
        if isinstance(chk, dict):
            if not isinstance(v, dict):
                raise Invalid("INVALID_FIELD")
            _check_fields(v, chk)
        elif chk is not None and not chk(v):
            raise Invalid("INVALID_FIELD")


def _check_ruleset(rs: dict):
    rules = rs.get("rules")
    if rules is None or rs.get("default") is None:
        raise Invalid("MISSING_FIELD")
    if not isinstance(rules, list) or not isinstance(rs["default"], dict):
        raise Invalid("INVALID_FIELD")


def validate_static(body) -> None:
    """Everything that does not need session state. Raises Invalid."""
    if not isinstance(body, dict):
        raise Invalid("MALFORMED_JSON")
    for f in ("session_id", "seq", "type", "ts", "received_at"):
        if f not in body or body[f] is None:
            raise Invalid("MISSING_FIELD")
    if not isinstance(body["session_id"], str) or not body["session_id"]:
        raise Invalid("INVALID_FIELD")
    if not POS(body["seq"]):
        raise Invalid("INVALID_FIELD")
    if not isinstance(body["type"], str):
        raise Invalid("INVALID_FIELD")
    t, r = parse_ts(body["ts"]), parse_ts(body["received_at"])
    if t is None or r is None or r < t:
        raise Invalid("INVALID_FIELD")
    typ = body["type"]
    if typ not in EVENT_TYPES:
        raise Invalid("UNKNOWN_TYPE")
    _check_fields(body, SCHEMA[typ])
    for opt in OPTIONAL_STR.get(typ, ()):
        if body.get(opt) is not None and not isinstance(body[opt], str):
            raise Invalid("INVALID_FIELD")
    if typ == "TRANSFER":
        cp = body["counterparty"]
        if "first_seen" not in cp:
            raise Invalid("MISSING_FIELD")
        if cp["first_seen"] is not None and parse_date(cp["first_seen"]) is None:
            raise Invalid("INVALID_FIELD")
    elif typ == "SESSION_START":
        cfg = body["config"]
        _check_fields(cfg, CONFIG)
        accs = cfg["accounts"]
        if not isinstance(accs, list):
            raise Invalid("INVALID_FIELD")
        for a in accs:
            if not isinstance(a, dict):
                raise Invalid("INVALID_FIELD")
            _check_fields(a, ACCOUNT)
        _check_ruleset(cfg["rules"])
    elif typ == "RULES_UPDATE":
        _check_ruleset(body["rules"])


def validate_accounts(body: dict, accounts: dict) -> None:
    # Only money events carry an account (PS §8.4). Unlisted account_id/amount fields on other types are ignored.
    if body["type"] in MONEY_IN_TYPES or body["type"] in MONEY_OUT_TYPES:
        if body["account_id"] not in accounts:
            raise Invalid("UNKNOWN_ACCOUNT")
        if body["type"] == "TRANSFER" and body["rail"] == "INTERNAL":
            if body["counterparty"]["account_id"] not in accounts:
                raise Invalid("UNKNOWN_ACCOUNT")


# ---- projection: the engine only ever sees fields the spec lists for the event's type (PS §7.2:
#      "Fields that are not listed ... may appear on any event. Ignore them.")
ENVELOPE = ("session_id", "seq", "type", "ts", "received_at")
_NESTED = {"customer": CUSTOMER, "counterparty": {**COUNTERPARTY, "first_seen": None},
           "beneficiary": BENEFICIARY, "merchant": MERCHANT}


def project(body: dict) -> dict:
    typ = body["type"]
    if typ in ("SESSION_START", "RULES_UPDATE"):
        return body
    out = {k: body[k] for k in ENVELOPE}
    for name in list(SCHEMA[typ]) + list(OPTIONAL_STR.get(typ, ())):
        if name not in body:
            continue
        v = body[name]
        if name in _NESTED and isinstance(v, dict):
            v = {k: v[k] for k in _NESTED[name] if k in v}
        out[name] = v
    return out
