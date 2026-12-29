"""時間解析及換算。

規則：
- 庫內一律存 UTC naive datetime（欄名 *_utc）。
- 輸入時間戳必須帶偏移（+08:00 / Z）；無偏移即拒收。
- 只有日期的公布時間：以來源時區當日 23:59:59 計（保守）。
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

UTC = timezone.utc
HK_TZ = "Asia/Hong_Kong"

_DT_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?(Z|[+-]\d{2}:\d{2})$"
)
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_WAYBACK_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})$")


class TimeParseError(ValueError):
    pass


def parse_dt_offset(text: str) -> datetime:
    """解析帶偏移的 ISO 8601 時間，回傳 aware UTC。"""
    s = (text or "").strip()
    m = _DT_RE.match(s)
    if not m:
        raise TimeParseError(
            f"時間格式須為 YYYY-MM-DDTHH:MM[:SS](Z|±HH:MM)，並帶時區偏移；收到：{text!r}"
        )
    y, mo, d, h, mi, sec, frac, off = m.groups()
    if off == "Z":
        tz = UTC
    else:
        sign = 1 if off[0] == "+" else -1
        tz = timezone(sign * timedelta(hours=int(off[1:3]), minutes=int(off[4:6])))
    micro = int((frac or "0").ljust(6, "0"))
    try:
        dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec or 0), micro, tzinfo=tz)
    except ValueError as exc:
        raise TimeParseError(f"無效日期時間：{text!r}（{exc}）") from exc
    return dt.astimezone(UTC)


def parse_date(text: str) -> date:
    s = (text or "").strip()
    m = _DATE_RE.match(s)
    if not m:
        raise TimeParseError(f"日期格式須為 YYYY-MM-DD；收到：{text!r}")
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError as exc:
        raise TimeParseError(f"無效日期：{text!r}（{exc}）") from exc


def parse_hhmm(text: str) -> time:
    s = (text or "").strip()
    m = _HHMM_RE.match(s)
    if not m:
        raise TimeParseError(f"時間格式須為 HH:MM（24 小時）；收到：{text!r}")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise TimeParseError(f"無效時間：{text!r}")
    return time(h, mi)


def end_of_local_day(d: date, tz: str) -> datetime:
    return datetime.combine(d, time(23, 59, 59), ZoneInfo(tz)).astimezone(UTC)


def parse_dt_or_date(text: str, date_tz: str) -> tuple[datetime, bool]:
    """解析帶偏移時間戳，或只有日期（以 date_tz 當日 23:59:59 計）。回傳 (UTC, 是否只有日期)。"""
    s = (text or "").strip()
    if _DATE_RE.match(s):
        return end_of_local_day(parse_date(s), date_tz), True
    return parse_dt_offset(s), False


def local_to_utc(d: date, t: time, tz: str) -> datetime:
    return datetime.combine(d, t, ZoneInfo(tz)).astimezone(UTC)


def to_db(dt: datetime | None) -> datetime | None:
    """aware → naive UTC（存庫用）。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(UTC).replace(tzinfo=None)


def as_utc(dt: datetime | None) -> datetime | None:
    """naive（視作 UTC）或 aware → aware UTC。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso_z(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return as_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def fmt_in_tz(dt: datetime | None, tz: str, with_date: bool = True) -> str | None:
    if dt is None:
        return None
    local = as_utc(dt).astimezone(ZoneInfo(tz))
    return local.strftime("%Y-%m-%d %H:%M" if with_date else "%H:%M")


def local_date_of(dt: datetime, tz: str) -> date:
    return as_utc(dt).astimezone(ZoneInfo(tz)).date()


def season_start_year(d: date, birthday_mmdd: str) -> int:
    """官方生日（MM-DD）起計的馬齡年度開始年份。"""
    mm, dd = (int(x) for x in birthday_mmdd.split("-"))
    return d.year if (d.month, d.day) >= (mm, dd) else d.year - 1


def parse_http_date(text: str) -> datetime:
    try:
        dt = parsedate_to_datetime(text.strip())
    except (TypeError, ValueError) as exc:
        raise TimeParseError(f"HTTP 日期格式無效：{text!r}") from exc
    if dt is None:
        raise TimeParseError(f"HTTP 日期格式無效：{text!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def parse_wayback_ts(text: str) -> datetime:
    m = _WAYBACK_RE.match((text or "").strip())
    if not m:
        raise TimeParseError(f"Wayback 時間戳須為 14 位數字 YYYYMMDDhhmmss；收到：{text!r}")
    return datetime(*(int(g) for g in m.groups()), tzinfo=UTC)


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)
