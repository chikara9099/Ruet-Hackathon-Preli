"""Fast JSON with exact-integer safety.

orjson is ~5-10x faster than the stdlib, but it turns integers beyond 64 bits into floats on load and
refuses them on dump. The spec allows numbers beyond 32 bits, so: bodies with 19+ digit runs go through
the stdlib, and dumps fall back to the stdlib on overflow.
"""
from __future__ import annotations

import json
import re

try:
    import orjson
except Exception:  # noqa: BLE001
    orjson = None

_BIG = re.compile(rb"\d{19,}")


def _reject_constant(x):
    raise ValueError(f"invalid JSON constant {x}")


def loads(raw: bytes):
    """Raises ValueError on malformed JSON (incl. NaN/Infinity and invalid UTF-8)."""
    if orjson is not None and not _BIG.search(raw):
        try:
            return orjson.loads(raw)
        except orjson.JSONDecodeError as e:
            raise ValueError(str(e)) from e
    return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)


def dumps(obj) -> bytes:
    if orjson is not None:
        try:
            return orjson.dumps(obj)
        except TypeError:
            pass
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def canonical(obj) -> str:
    """Deterministic text for payload comparison (sorted keys)."""
    if orjson is not None:
        try:
            return orjson.dumps(obj, option=orjson.OPT_SORT_KEYS).decode("utf-8")
        except TypeError:
            pass
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
