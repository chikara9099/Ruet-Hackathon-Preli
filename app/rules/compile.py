"""Ruleset compilation: deterministic parser first, OpenAI fallback, cache, never fails."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections import Counter
from dataclasses import dataclass, field

from .. import metrics
from ..evaluator import facts_read
from . import llm
from .check import BadRule, canon, clean_rule, text_score
from .keywords import FACT_KEYWORDS
from .outcome import normalize, parse_outcome
from .parser import parse_condition

log = logging.getLogger("nw.compile")

BUDGET_S = float(os.environ.get("NW_COMPILE_BUDGET_S", "6.0"))
CACHE_PATH = os.environ.get("NW_CACHE_PATH", "data/rule_cache.json")

_cache: dict[str, dict] = {}
_inflight: dict[str, asyncio.Task] = {}


def _load_cache():
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            _cache.update(json.load(f))
    except Exception:  # noqa: BLE001
        pass


def _save_cache():
    try:
        os.makedirs(os.path.dirname(CACHE_PATH) or ".", exist_ok=True)
        tmp = CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False)
        os.replace(tmp, CACHE_PATH)
    except Exception:  # noqa: BLE001
        pass


_load_cache()


@dataclass
class CompiledRuleset:
    version: str
    default: dict
    rules: list[dict] = field(default_factory=list)
    fact_names: list[str] = field(default_factory=list)


def _compiler_version() -> str:
    """Any change to the compiler invalidates cached compilations (no stale wrong rules after a redeploy)."""
    h = hashlib.sha256()
    here = os.path.dirname(os.path.abspath(__file__))
    for f in ("parser.py", "outcome.py", "check.py", "keywords.py", "llm.py"):
        try:
            with open(os.path.join(here, f), "rb") as fh:
                h.update(fh.read().replace(b"\r\n", b"\n"))
        except OSError:
            pass
    h.update(llm.MODEL.encode() + llm.ESCALATE_MODEL.encode())
    return h.hexdigest()[:12]


COMPILER_VERSION = _compiler_version()


def _key(text: str) -> str:
    return hashlib.sha256((COMPILER_VERSION + "|" + normalize(text)).encode("utf-8")).hexdigest()


async def _compile_text_uncached(text: str) -> dict | None:
    """Return {'when','then','stop','src'} or None (never matches)."""
    text_n = normalize(text)
    outcome = parse_outcome(text_n)
    parsed = None
    try:
        cond, confident = parse_condition(text_n)
    except Exception as e:  # noqa: BLE001
        log.warning("parser crashed: %s", e)
        cond, confident = None, False
    if cond is not None and outcome is not None:
        try:
            parsed = clean_rule({"when": cond, **outcome})
        except BadRule:
            parsed = None
    if parsed is not None and confident and text_score(parsed, text_n)[0]:
        return {**parsed, "src": "parser"}

    def clean_all(raws):
        out = []
        for raw in raws:
            try:
                r = clean_rule(raw)
            except BadRule:
                continue
            if outcome is not None:  # deterministic outcome always wins
                r["then"], r["stop"] = outcome["then"], outcome["stop"]
            out.append(r)
        return out

    # Consume LLM samples as they complete; stop as soon as 2 consistent candidates agree
    # (the parser's low-confidence guess counts as one vote).
    cands: list[dict] = []
    seed = [parsed] if parsed is not None and text_score(parsed, text_n)[0] else []
    tasks = llm.sample_tasks(text_n)
    for fut in asyncio.as_completed(tasks):
        try:
            raw = await fut
        except Exception:  # noqa: BLE001
            raw = None
        cands += clean_all([raw] if isinstance(raw, dict) else [])
        best, votes = _vote(cands + seed, text_n)
        if best is not None and votes >= 2 and cands and text_score(best, text_n)[0]:
            for t in tasks:
                t.cancel()
            return _tag(best, text_n)
    best, votes = _vote(cands + seed, text_n) if cands else (None, 0)
    # Accept without escalating only when 2 votes agree AND the winner passes the text cross-check;
    # an inconsistent winner gets a second opinion from the stronger model first.
    if best is not None and ((votes >= 2 and text_score(best, text_n)[0]) or not llm.ESCALATE_MODEL):
        return _tag(best, text_n)
    strong = clean_all(await llm.compile_escalate(text_n))
    if strong:
        best2, _ = _vote(strong + cands + seed, text_n, weight_first=2)
        if best2 is not None:
            return _tag(best2, text_n)
    if best is not None:
        return _tag(best, text_n)
    if parsed is not None:
        return {**parsed, "src": "parser-lowconf"}
    return None


def parser_guess(text: str) -> dict | None:
    """The parser's best reading, even when not confident. Used for a rule whose full compile missed the
    ruleset budget: a likely-right rule for this night beats a rule that never matches. Not cached."""
    try:
        text_n = normalize(text)
        outcome = parse_outcome(text_n)
        cond, _ = parse_condition(text_n)
        if cond is None or outcome is None:
            return None
        return {**clean_rule({"when": cond, **outcome}), "src": "parser-timeout"}
    except Exception:  # noqa: BLE001
        return None


def _tag(rule: dict, text: str) -> dict:
    """LLM results that fail the text cross-check are still used (better than nothing) but NOT cached,
    so the next night retries instead of locking in a possibly wrong rule."""
    return {**rule, "src": "llm" if text_score(rule, text)[0] else "llm-unverified"}


def _vote(cands: list[dict], text: str, weight_first: int = 1):
    """Majority vote over canonical forms, preferring candidates consistent with the text."""
    if not cands:
        return None, 0
    consistent = [r for r in cands if text_score(r, text)[0]]
    pool = consistent or cands
    counts: Counter = Counter()
    for i, r in enumerate(pool):
        counts[canon(r)] += weight_first if i == 0 and r is cands[0] else 1
    best_key, n = counts.most_common(1)[0]
    for r in pool:  # stable tie-break: earliest candidate in the top group
        if counts[canon(r)] == n:
            best_key = canon(r)
            break
    return json.loads(best_key), n


async def compile_text(text: str) -> dict | None:
    k = _key(text)
    if k in _cache:
        metrics.RULE_COMPILES.labels("cache").inc()
        return _cache[k]
    task = _inflight.get(k)
    if task is None:
        async def run():
            try:
                res = await _compile_text_uncached(text)
                metrics.RULE_COMPILES.labels(res.get("src") if res else "none").inc()
                if res is not None and res.get("src") in ("parser", "llm"):
                    _cache[k] = res
                    _save_cache()
                return res
            finally:
                _inflight.pop(k, None)
        task = asyncio.ensure_future(run())
        _inflight[k] = task
    return await asyncio.shield(task)


def _sort_key(r: dict):
    return (r.get("priority", 0), r.get("id", ""))


async def compile_ruleset(rs: dict) -> CompiledRuleset:
    """Never raises. Rules that cannot be compiled never match."""
    default = rs.get("default") or {"decision": "APPROVE", "reason": "NONE"}
    raw_rules = sorted([r for r in rs.get("rules", []) if isinstance(r, dict)], key=_sort_key)
    texts = [r.get("text") or "" for r in raw_rules]

    async def one(t):
        try:
            return await compile_text(t)
        except Exception as e:  # noqa: BLE001
            log.warning("compile failed: %s", e)
            return None

    t0 = time.perf_counter()
    tasks = [asyncio.ensure_future(one(t)) for t in texts]
    done, _ = await asyncio.wait(tasks, timeout=BUDGET_S) if tasks else (set(), set())
    metrics.RULESET_SECONDS.observe(time.perf_counter() - t0)
    out = CompiledRuleset(version=str(rs.get("version", "")), default=default)
    for r, t in zip(raw_rules, tasks):
        c = t.result() if t in done and not t.cancelled() and t.exception() is None else None
        if c is None and t not in done:
            # missed the budget: the full compile keeps running (and is cached for later nights);
            # for this night use the parser's best guess instead of a rule that never matches
            c = parser_guess(r.get("text") or "")
            log.warning("rule %s missed the %.1fs budget; using parser guess: %s", r.get("id"), BUDGET_S, c is not None)
        if c is None:
            log.warning("rule %s not compiled; it will never match", r.get("id"))
        out.rules.append({
            "id": r.get("id"), "priority": r.get("priority", 0), "enabled": bool(r.get("enabled", True)),
            "when": c["when"] if c else None,
            "then": c["then"] if c else {"decision": "APPROVE", "reason": "NONE", "freeze": False},
            "stop": c["stop"] if c else False, "src": c.get("src") if c else "none",
            "text": r.get("text") or "",
        })
    _set_fact_names(out)
    return out


def _set_fact_names(rs: CompiledRuleset) -> None:
    names: list[str] = []
    for r in rs.rules:
        if r["enabled"] and r["when"] is not None:
            facts_read(r["when"], names)
    rs.fact_names = [n for n in names if n in FACT_KEYWORDS]


_UNRELIABLE = ("none", "parser-timeout", "llm-unverified", "parser-lowconf")


def patch_from_previous(new: CompiledRuleset, prev: CompiledRuleset | None) -> CompiledRuleset:
    """A rule of an update that could not be reliably compiled (missed the budget, failed the text
    cross-check, or no compile at all) reuses the previous ruleset's VERIFIED compile of the same rule id,
    when the new text's numbers and quoted strings match it (the desk often re-says the same rule in
    other words). The outcome (decision/reason/freeze/stop) always comes from the new text."""
    if prev is None:
        return new
    old = {r["id"]: r for r in prev.rules if r.get("when") is not None and r.get("src") in ("parser", "llm", "test")}
    changed = False
    for r in new.rules:
        o = old.get(r["id"])
        if o is None or r.get("src") not in _UNRELIABLE:
            continue
        text_n = normalize(r.get("text") or "")
        cand = {"when": o["when"], "then": o["then"], "stop": o["stop"]}
        oc = parse_outcome(text_n)
        if oc is not None:
            cand["then"], cand["stop"] = oc["then"], oc["stop"]
        if not text_score(cand, text_n)[0]:
            continue
        log.warning("rule %s: %s compile replaced by the previous verified rule of the same id", r["id"], r.get("src"))
        r.update(when=cand["when"], then=cand["then"], stop=cand["stop"], src="previous-id")
        changed = True
    if changed:
        _set_fact_names(new)
    return new
