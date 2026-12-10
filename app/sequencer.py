"""Per-session ordering, gap timeout, duplicates, stale events (Problem Statement §6, §8.4)."""
from __future__ import annotations

import asyncio
import logging
import time

from . import jsonx, metrics
from .features import Rec
from .pipeline import ack, apply_event
from .rules.compile import CompiledRuleset, compile_ruleset, patch_from_previous
from .session import Pending, Session
from .timeutil import parse_ts
from .validation import Invalid, project, validate_accounts, validate_static

log = logging.getLogger("nw.seq")

SESSION_TTL_S = 15 * 60


def payload_hash(body: dict) -> str:
    return jsonx.canonical({k: v for k, v in body.items() if k != "received_at"})


def err(code: str, status: int = 400) -> tuple[int, dict]:
    return status, {"error": code}


class Engine:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self._bg: set[asyncio.Task] = set()      # strong refs to background pumps (asyncio keeps only weak ones)

    # ------------------------------------------------------------------ entry
    async def handle(self, body) -> tuple[int, dict]:
        try:
            validate_static(body)
        except Invalid as e:
            return err(e.code, e.status)
        sid, typ, seq = body["session_id"], body["type"], body["seq"]
        s = self.sessions.get(sid)
        if s is None:
            if typ != "SESSION_START":
                return err("UNKNOWN_SESSION")
            s = Session.from_start(body)
            self.sessions[sid] = s
        try:
            validate_accounts(body, s.accounts)
        except Invalid as e:
            return err(e.code, e.status)

        ph = payload_hash(body)
        if seq in s.processed:
            st, resp, h = s.processed[seq]
            return (st, resp) if h == ph else err("PAYLOAD_MISMATCH", 409)
        p = s.pending.get(seq)
        if p is not None:
            if p.phash != ph:
                return err("PAYLOAD_MISMATCH", 409)
            return await asyncio.shield(p.future)
        if seq < max(s.next_seq, s.giveup_below):
            # every unprocessed, non-pending seq below the watermark was given up
            return err("STALE_SEQ", 409)

        loop = asyncio.get_running_loop()
        rec = Rec(seq=seq, type=typ, t=parse_ts(body["ts"]), ev=project(body))
        p = Pending(body=body, phash=ph, future=loop.create_future(), arrival=time.monotonic(), rec=rec)
        s.pending[seq] = p
        if typ == "SESSION_START":
            s.compile_tasks[seq] = asyncio.ensure_future(compile_ruleset(body["config"]["rules"]))
        elif typ == "RULES_UPDATE":
            s.compile_tasks[seq] = asyncio.ensure_future(compile_ruleset(body["rules"]))
        self._schedule_gap(s)          # before waiting for the lock: give-ups must not wait for a slow compile
        # Pump in the background: this request answers as soon as ITS event is processed, not after every
        # later buffered event (e.g. a slow RULES_UPDATE compile) that the same pump goes on to process.
        self._spawn_pump(s)
        return await asyncio.shield(p.future)

    # ------------------------------------------------------------------ ordering
    def _spawn_pump(self, s: Session) -> None:
        task = asyncio.ensure_future(self._pump(s))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _pump(self, s: Session) -> None:
        async with s.lock:
            while True:
                seq = s.next_seq
                p = s.pending.get(seq)
                if p is None:
                    if seq < s.giveup_below:
                        # jump over given-up seqs in O(1): to the next pending seq or the watermark
                        nxt = [q for q in s.pending if q > seq]
                        s.next_seq = min(nxt + [s.giveup_below]) if nxt else s.giveup_below
                        continue
                    break
                status, resp = await self._process(s, p)
                s.processed[seq] = (status, resp, p.phash)
                del s.pending[seq]
                s.next_seq = seq + 1
                if not p.future.done():
                    p.future.set_result((status, resp))
        self._schedule_gap(s)

    @staticmethod
    def _first_gap(s: Session):
        """(m, hi): m = first seq that is neither processed, pending nor given up; hi = lowest pending
        seq above it. None when nothing is waiting behind a gap."""
        m = s.next_seq
        while True:
            if m in s.pending:
                m += 1
            elif m < s.giveup_below:
                m = s.giveup_below
            else:
                break
        above = [q for q in s.pending if q > m]
        return (m, min(above)) if above else None

    def _schedule_gap(self, s: Session) -> None:
        if s.gap_task is not None and not s.gap_task.done():
            return
        if self._first_gap(s) is None:
            return
        s.gap_task = asyncio.ensure_future(self._gap_loop(s))

    async def _gap_loop(self, s: Session) -> None:
        """Gives up missing seqs independently of the session lock, so a slow ruleset compile can't delay a
        give-up (a late copy must then get STALE_SEQ). Events behind the gap wait at most gap_timeout."""
        try:
            while True:
                gap = self._first_gap(s)
                if gap is None:
                    return
                m, hi = gap
                start = min(p.arrival for q, p in s.pending.items() if q > m)
                delay = start + s.gap_timeout_s - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                    continue
                s.giveup_below = max(s.giveup_below, hi)
                metrics.GAP_GIVEUPS.inc(hi - m)
                log.info("session %s: gave up seq %s..%s", s.session_id, m, hi - 1)
                self._spawn_pump(s)
        finally:
            s.gap_task = None

    # ------------------------------------------------------------------ processing
    async def _process(self, s: Session, p: Pending) -> tuple[int, dict]:
        rec = p.rec
        try:
            if rec.type in ("SESSION_START", "RULES_UPDATE"):
                task = s.compile_tasks.pop(rec.seq, None)
                rs: CompiledRuleset | None = None
                if task is not None:
                    try:
                        rs = await task
                    except Exception as e:  # noqa: BLE001
                        log.exception("compile crashed: %s", e)
                if rs is not None:
                    s.ruleset = patch_from_previous(rs, s.ruleset)
                elif s.ruleset is None:
                    src = rec.ev["config"]["rules"] if rec.type == "SESSION_START" else rec.ev["rules"]
                    s.ruleset = CompiledRuleset(version="", default=src.get("default") or
                                                {"decision": "APPROVE", "reason": "NONE"})
                s.history.append(rec)
                s.events[rec.seq] = rec
                return 200, ack()
            if rec.type == "SESSION_END":
                s.ended_at = time.monotonic()
                self._gc()
            return apply_event(s, rec)
        except Exception as e:  # noqa: BLE001
            log.exception("processing seq %s failed: %s", rec.seq, e)
            return 200, ack()

    def _gc(self) -> None:
        now = time.monotonic()
        dead = [k for k, v in self.sessions.items() if v.ended_at and now - v.ended_at > SESSION_TTL_S]
        for k in dead:
            del self.sessions[k]
