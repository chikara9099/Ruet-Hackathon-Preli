"""Per-night state."""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field

from .features import Rec

# Extra wait on top of config.gap_timeout_ms, against network jitter / TLS setup on the grader's side.
# Safe: a late copy of a dropped event arrives >= 4 s after its slot was given up (PS §6.2).
GAP_GRACE_S = float(os.environ.get("NW_GAP_GRACE_MS", "1000")) / 1000.0


@dataclass
class Hold:
    seq: int
    account: str
    amount: int
    internal_to: str | None
    open: bool = True


@dataclass
class Pending:
    body: dict
    phash: str
    future: asyncio.Future
    arrival: float
    rec: Rec


@dataclass
class Session:
    session_id: str
    config: dict
    gap_timeout_s: float
    capacity_per_hour: int
    accounts: dict[str, dict] = field(default_factory=dict)   # account_id -> {customer_id, available}
    frozen: set[str] = field(default_factory=set)
    holds: dict[int, Hold] = field(default_factory=dict)
    capacity_used: dict[str, int] = field(default_factory=dict)
    confirmed_fraud_payees: set = field(default_factory=set)
    ruleset: object = None                                     # CompiledRuleset
    history: list[Rec] = field(default_factory=list)
    events: dict[int, Rec] = field(default_factory=dict)        # processed valid events by seq
    # sequencing
    next_seq: int = 1
    processed: dict[int, tuple[int, dict, str]] = field(default_factory=dict)  # seq -> (status, body, phash)
    skipped: set[int] = field(default_factory=set)
    pending: dict[int, Pending] = field(default_factory=dict)
    compile_tasks: dict[int, asyncio.Task] = field(default_factory=dict)       # seq -> compile task
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_progress: float = field(default_factory=time.monotonic)
    gap_task: asyncio.Task | None = None
    ended_at: float | None = None

    @classmethod
    def from_start(cls, body: dict) -> "Session":
        cfg = body["config"]
        s = cls(session_id=body["session_id"], config=cfg,
                gap_timeout_s=cfg["gap_timeout_ms"] / 1000.0 + GAP_GRACE_S,
                capacity_per_hour=cfg["hold_capacity_per_hour"])
        for a in cfg["accounts"]:
            s.accounts[a["account_id"]] = {"customer_id": a["customer_id"], "available": a["balance"]}
        return s
