"""Keyword table (Rule Language §2): the single source of truth.

FEATURES drives app/features.py; BUILTINS drives built-in facts. EVENT_FIELDS lists event.* keywords.
Descriptions are also used to build the LLM prompt.
"""
from __future__ import annotations

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_IN_TYPES = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_OUT_TYPES = OUT_TYPES

EVENT_TYPES = (
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
    "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
    "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
)

EVENT_FIELDS = {
    "event.type": "The event type (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, ...).",
    "event.amount": "The amount in whole Taka.",
    "event.account_id": "The customer's own account at the bank.",
    "event.customer.id": "The customer.",
    "event.customer.segment": "Customer segment: STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY or GENERAL.",
    "event.customer.age_band": "Customer age band: 18-25, 26-35, 36-45, 46-59 or 60+.",
    "event.customer.account_age_days": "Days since the customer's account was opened.",
    "event.customer.last_active_days": "Days since the customer was last active before tonight.",
    "event.customer.avg_monthly_out": "The customer's average monthly outgoing amount in Taka.",
    "event.customer.home_geo": "The customer's usual city or district.",
    "event.geo": "Where this event was made (transfer, MFS cash-out, login).",
    "event.device_id": "The device used (transfer, login, password reset).",
    "event.rail": "The transfer rail: NPSB, BEFTN, RTGS or INTERNAL.",
    "event.memo": "Free text the customer wrote on a transfer or MFS cash-out; may be absent or null.",
    "event.counterparty.account_id": "The payee's account (transfer).",
    "event.counterparty.bank": "The payee's bank (transfer).",
    "event.counterparty.name": "The payee's name (transfer).",
    "event.counterparty.first_seen": "The date this customer first paid this payee, or null if never (transfer).",
    "event.agent_id": "The MFS agent who paid the cash out.",
    "event.card_id": "The card used (card payment).",
    "event.merchant.id": "The merchant (card payment).",
    "event.merchant.category": "What the merchant sells, e.g. GROCERY (card payment).",
    "event.merchant.country": "The merchant's country, e.g. BD (card payment).",
    "event.entry_mode": "How the card was used: ONLINE or POS.",
    "event.biller_category": "What kind of bill, e.g. ELECTRICITY (bill payment).",
    "event.source": "Who paid the salary (salary credit).",
    "event.source_country": "Where the remittance came from (incoming remittance).",
    "event.success": "Whether the login worked (login).",
    "event.old_device_id": "The device before the change (device change).",
    "event.new_device_id": "The device after the change (device change).",
    "event.method": "How the password was reset, e.g. SMS_OTP or CALL_CENTER (password reset).",
    "event.beneficiary.account_id": "The account saved as a payee (beneficiary add).",
    "event.beneficiary.bank": "The saved payee's bank (beneficiary add).",
    "event.beneficiary.name": "The saved payee's name (beneficiary add).",
    "event.ref_seq": "The seq of the earlier event the verdict is about (analyst verdict).",
    "event.verdict": "FRAUD or LEGIT (analyst verdict).",
}

BUILTINS = {
    "account.balance": "integer. What the customer could still spend from account_id just before this event. Money-out events only.",
    "txn.hour": "integer. The hour a clock in Dhaka showed when the event happened, 0-23. Money-out events only.",
    "txn.geo_is_home": "boolean. Whether geo is exactly customer.home_geo. Money-out events that carry a geo; missing on the others.",
    "txn.amount_pct_of_monthly_avg": "integer. floor(amount x 100 / max(1, avg_monthly_out)). Money-out events only.",
    "counterparty.is_new": "boolean. Whether this is a transfer to a payee this customer has never paid before (first_seen is null). Transfers only.",
    "counterparty.first_seen_days": "integer. How many days ago, on a Dhaka calendar, the customer first paid this payee. Missing if first_seen is null. Transfers only.",
    "counterparty.confirmed_fraud": "boolean. Whether the bank's analysts have confirmed this payee as a fraudster (a FRAUD verdict on an earlier transfer to it). Transfers only.",
    "counterparty.mins_since_beneficiary_add": "integer. Full minutes since this customer last added this payee as a beneficiary. Missing if never. Transfers only.",
}

# Feature spec fields:
#   kind: count | sum | max | distinct | last | since
#   types: event types that count
#   key: account | customer | card | device | payee  (shared with current event)
#   filt: optional filter name (see features.FILTERS)
#   win: window minutes (None = whole night)
#   inc: current event also counts if it qualifies
#   field: dotted field for sum/max/distinct/last
#   empty: "zero" or "missing"
_ACC, _CUST, _CARD, _DEV, _PAYEE = "account", "customer", "card", "device", "payee"

FEATURES: dict[str, dict] = {
    "f.agents_90m": dict(kind="distinct", field="agent_id", types=("MFS_CASHOUT",), key=_ACC, win=90, inc=True),
    "f.bills_20m": dict(kind="count", types=("BILL_PAY",), key=_ACC, win=20),
    "f.card_30m": dict(kind="count", types=("CARD_TXN",), key=_CARD, win=30),
    "f.card_cnt_5m": dict(kind="count", types=("CARD_TXN",), key=_CARD, win=5),
    "f.card_count_10m": dict(kind="count", types=("CARD_TXN",), key=_CARD, win=10),
    "f.card_max_120m": dict(kind="max", field="amount", types=("CARD_TXN",), key=_CARD, win=120, inc=True),
    "f.card_max_30m": dict(kind="max", field="amount", types=("CARD_TXN",), key=_CARD, win=30),
    "f.card_txn_15m": dict(kind="count", types=("CARD_TXN",), key=_CARD, win=15),
    "f.cash_count_60m": dict(kind="count", types=("MFS_CASHOUT",), key=_CUST, win=60),
    "f.cash_max_45m": dict(kind="max", field="amount", types=("MFS_CASHOUT",), key=_ACC, win=45),
    "f.cashouts_10m": dict(kind="count", types=("MFS_CASHOUT",), key=_ACC, win=10),
    "f.cp_senders_30m": dict(kind="distinct", field="account_id", types=("TRANSFER",), key=_PAYEE, win=30, inc=True),
    "f.cust_amt_60m": dict(kind="sum", field="amount", types=("TRANSFER", "LOGIN"), key=_CUST, win=60),
    "f.dev_big_60m": dict(kind="count", types=("TRANSFER", "MFS_CASHOUT"), key=_DEV, win=60, filt="amount_ge_10000"),
    "f.dev_fail_30m": dict(kind="count", types=("LOGIN",), key=_DEV, win=30, filt="failed"),
    "f.dev_people_60m": dict(kind="distinct", field="customer.id", types=("LOGIN", "TRANSFER"), key=_DEV, win=60),
    "f.devices_60m": dict(kind="distinct", field="device_id", types=("LOGIN",), key=_CUST, win=60),
    "f.failed_25m": dict(kind="count", types=("LOGIN",), key=_CUST, win=25, filt="failed"),
    "f.last_memo": dict(kind="last", field="memo", types=("TRANSFER",), key=_ACC),
    "f.last_out_memo": dict(kind="last", field="memo", types=("TRANSFER", "MFS_CASHOUT"), key=_ACC),
    "f.last_reset_method": dict(kind="last", field="method", types=("PASSWORD_RESET",), key=_CUST),
    "f.mins_since_device_change": dict(kind="since", types=("DEVICE_CHANGE",), key=_CUST),
    "f.mins_since_fail": dict(kind="since", types=("LOGIN",), key=_CUST, filt="failed"),
    "f.mins_since_login": dict(kind="since", types=("LOGIN",), key=_CUST, filt="succeeded"),
    "f.mins_since_out": dict(kind="since", types=OUT_TYPES, key=_ACC),
    "f.mins_since_reset": dict(kind="since", types=("PASSWORD_RESET",), key=_CUST),
    "f.mins_since_sim_swap": dict(kind="since", types=("SIM_SWAP",), key=_CUST),
    "f.new_device": dict(kind="last", field="new_device_id", types=("DEVICE_CHANGE",), key=_CUST),
    "f.out_cnt_60m": dict(kind="count", types=OUT_TYPES, key=_ACC, win=60),
    "f.out_new_sum_90m": dict(kind="sum", field="amount", types=("TRANSFER",), key=_ACC, win=90, filt="new_payee"),
    "f.out_sum_30m_inc": dict(kind="sum", field="amount", types=OUT_TYPES, key=_ACC, win=30, inc=True),
    "f.payers_60m": dict(kind="distinct", field="account_id", types=("TRANSFER",), key=_PAYEE, win=60),
    "f.senders_15m": dict(kind="distinct", field="account_id", types=("TRANSFER",), key=_PAYEE, win=15, inc=True),
    "f.senders_to_cp_60m": dict(kind="distinct", field="account_id", types=("TRANSFER",), key=_PAYEE, win=60, inc=True),
    "f.small_card_10m": dict(kind="count", types=("CARD_TXN",), key=_CARD, win=10, filt="amount_le_100"),
    "f.tr_max_60m": dict(kind="max", field="amount", types=("TRANSFER",), key=_ACC, win=60),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = dict(kind="count", types=("LOGIN",), key=_CUST, win=_n, filt="failed")
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = dict(kind="count", types=OUT_TYPES, key=_ACC, win=_n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = dict(kind="sum", field="amount", types=OUT_TYPES, key=_ACC, win=_n)

for _spec in FEATURES.values():
    _spec.setdefault("inc", False)
    _spec.setdefault("filt", None)
    _spec.setdefault("win", None)
    _spec.setdefault("field", None)
    _spec["empty"] = "zero" if _spec["kind"] in ("count", "sum", "distinct") else "missing"

FACT_KEYWORDS = set(BUILTINS) | set(FEATURES)          # echoed in `facts`
ALL_KEYWORDS = FACT_KEYWORDS | set(EVENT_FIELDS)
UNKNOWN_FACT = "?unknown"                              # compiled target for anything not in the table

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = ("ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE")
OPS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing")

_TYPE_WORDS = {
    "TRANSFER": "transfers", "MFS_CASHOUT": "MFS cash-outs", "CARD_TXN": "card payments",
    "BILL_PAY": "bill payments", "LOGIN": "logins", "SIM_SWAP": "SIM swaps",
    "DEVICE_CHANGE": "device changes", "PASSWORD_RESET": "password resets",
}
_KEY_WORDS = {_ACC: "same account (account_id)", _CUST: "same customer (customer.id)",
              _CARD: "same card (card_id)", _DEV: "same device (device_id)",
              _PAYEE: "same payee account (counterparty.account_id)"}
_FILT_WORDS = {"failed": " whose success equals false", "succeeded": " whose success equals true",
               "amount_ge_10000": " whose amount is at least 10000", "amount_le_100": " whose amount is at most 100",
               "new_payee": " whose counterparty.first_seen is missing or null"}


def describe_feature(name: str) -> str:
    s = FEATURES[name]
    types = " or ".join(_TYPE_WORDS.get(t, t) for t in s["types"])
    filt = _FILT_WORDS.get(s["filt"], "") if s["filt"] else ""
    what = {
        "count": f"Number of earlier {types}",
        "sum": f"Sum of amount over earlier {types}",
        "max": f"Largest amount among earlier {types}",
        "distinct": f"Number of different {s['field']} values among earlier {types}",
        "last": f"The {s['field']} of the latest earlier event among {types}",
        "since": f"Whole minutes since the latest earlier event among {types}",
    }[s["kind"]]
    out = f"{what} of the {_KEY_WORDS[s['key']]}{filt}"
    if s["win"]:
        out += f", in the {s['win']} minutes before this event"
    out += ". The current event also counts." if s["inc"] else ". The current event does not count."
    out += " 0 if none." if s["empty"] == "zero" else " Missing if none."
    return out
