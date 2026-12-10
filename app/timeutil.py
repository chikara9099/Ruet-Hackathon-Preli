"""Timestamp helpers. All event timestamps are 'YYYY-MM-DDTHH:MM:SS+06:00'."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

DHAKA = timezone(timedelta(hours=6))
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_ts(s) -> int | None:
    """Epoch seconds, or None when malformed."""
    if not isinstance(s, str) or not TS_RE.match(s):
        return None
    try:
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        return None


def parse_date(s) -> date | None:
    if not isinstance(s, str) or not DATE_RE.match(s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def dhaka_dt(epoch: int) -> datetime:
    return datetime.fromtimestamp(epoch, DHAKA)


def dhaka_hour(epoch: int) -> int:
    return dhaka_dt(epoch).hour


def dhaka_hour_key(epoch: int) -> str:
    return dhaka_dt(epoch).strftime("%Y-%m-%dT%H")


def dhaka_date(epoch: int) -> date:
    return dhaka_dt(epoch).date()
