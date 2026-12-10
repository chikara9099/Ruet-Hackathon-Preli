"""Deterministic outcome parsing (Rule Language §1.7 'The outcome').

The desk always uses the same words for an outcome: approve/hold/decline, the reason phrase,
"freeze the account", "don't check any further rules" / "keep checking the rest".
"""
from __future__ import annotations

import re

QUOTED = re.compile(r'"[^"]*"|“[^”]*”')

_DECISION = re.compile(r"\b(approv(?:e|es|ed|ing)|hold(?:s|ing)?|held|declin(?:e|es|ed|ing))\b", re.I)
_REASONS = [
    (re.compile(r"\baccount[\s-]+takeover\b", re.I), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bmule[\s-]+activity\b", re.I), "MULE_ACTIVITY"),
    (re.compile(r"\bsocial[\s-]+engineering[\s-]+scam\b", re.I), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bcard[\s-]+testing\b", re.I), "CARD_TESTING"),
    (re.compile(r"\bdormant[\s-]+reactivation\b", re.I), "DORMANT_REACTIVATION"),
    (re.compile(r"\bno[\s-]+fraud[\s-]+reason\b", re.I), "NONE"),
]
_FREEZE = re.compile(r"\bfreez(?:e|es|ing)\b|\bfrozen\b", re.I)
_STOP = re.compile(r"\b(?:don'?t|do\s+not|never|no\s+need\s+to)\s+check\s+any\s+(?:further|more|other)\s+rules?\b"
                   r"|\bany\s+further\s+rules\b", re.I)
_CONT = re.compile(r"\bkeep\s+checking\s+the\s+rest\b", re.I)


_HOLD_VERB = re.compile(r"\b(these|the following|they|both of them|all of them|conditions|things|one of these|one of them)"
                        r"\s+(all\s+)?holds?\b", re.I)


def normalize(text: str) -> str:
    # Quoted values are exact (RL §1.7: case, spacing, punctuation and Bangla kept). Split them out FIRST
    # (straight or curly delimiters), turn curly delimiters into straight ones, and rewrite only the text
    # outside quotes (curly apostrophes, whitespace, "these hold").
    parts = re.split(r'("[^"]*"|“[^”]*”)', text)
    for i in range(len(parts)):
        if i % 2:
            q = parts[i]
            parts[i] = '"' + q[1:-1] + '"'          # content untouched
        else:
            p = parts[i].replace("’", "'").replace("‘", "'")
            p = re.sub(r"\s+", " ", p)
            # "all of these hold:" uses 'hold' as a verb, not as the HOLD decision
            parts[i] = _HOLD_VERB.sub(lambda m: f"{m.group(1)} {m.group(2) or ''}are true", p)
    return "".join(parts).strip()


def strip_quotes(text: str) -> str:
    return QUOTED.sub(' "" ', text)


def parse_outcome(text: str) -> dict | None:
    t = strip_quotes(normalize(text))
    decisions = {m.group(1).lower()[:4] for m in _DECISION.finditer(t)}
    dmap = {"appr": "APPROVE", "hold": "HOLD", "held": "HOLD", "decl": "DECLINE"}
    dset = {dmap[d] for d in decisions}
    if len(dset) != 1:
        return None
    reasons = {code for rx, code in _REASONS if rx.search(t)}
    if len(reasons) != 1:
        return None
    stop = bool(_STOP.search(t))
    cont = bool(_CONT.search(t))
    if stop == cont:
        return None
    decision = dset.pop()
    freeze = bool(_FREEZE.search(t)) and decision == "DECLINE"
    return {"then": {"decision": decision, "reason": reasons.pop(), "freeze": freeze}, "stop": stop}
