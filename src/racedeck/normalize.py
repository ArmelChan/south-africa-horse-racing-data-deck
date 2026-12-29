"""馬名／人名正規化、國別後綴、出生季。"""

from __future__ import annotations

import re
import unicodedata
from datetime import date

from racedeck.timeutil import season_start_year

_SUFFIX_RE = re.compile(r"\s*\(([A-Za-z]{2,4})\)\s*$")
_FOALING_RE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")


def _base_norm(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "")
    s = s.replace("’", "").replace("'", "").replace("`", "").replace(".", " ")
    s = s.replace("-", " ").replace("_", " ")
    s = re.sub(r"\s+", " ", s).strip().upper()
    return s


def split_suffix(raw_name: str) -> tuple[str, str | None]:
    """'SPLIT (AUS)' → ('SPLIT', 'AUS')。"""
    s = unicodedata.normalize("NFKC", raw_name or "").strip()
    m = _SUFFIX_RE.search(s)
    if m:
        return s[: m.start()].strip(), m.group(1).upper()
    return s, None


def normalize_horse(raw_name: str, suffix_col: str | None = None) -> tuple[str, str | None]:
    """回傳 (正規化馬名, 國別後綴)；後綴欄優先，否則由名後括號解析。"""
    base, parsed = split_suffix(raw_name)
    suffix = (suffix_col or "").strip().upper() or parsed
    suffix = suffix.strip("() ") if suffix else None
    return _base_norm(base), (suffix or None)


def effective_suffix(suffix: str | None, home: str) -> str:
    return (suffix or home).upper()


def normalize_person(raw: str | None) -> str | None:
    if raw is None or not raw.strip():
        return None
    s = _base_norm(raw)
    # 去掉見習生減磅標記，例如 "S KHUMALO (2)" → "S KHUMALO"
    s = re.sub(r"\s*\(\s*\d+(?:[.,]\d+)?\s*(KG)?\s*\)\s*$", "", s).strip()
    return s or None


def person_compatible(a: str | None, b: str | None) -> bool:
    """'C MURRAY' 與 'CALLAN MURRAY' 視作同一人寫法（同姓、名字首字母相同）。"""
    if not a or not b:
        return False
    if a == b:
        return True
    ta, tb = a.split(" "), b.split(" ")
    if ta[-1] != tb[-1]:
        return False
    fa, fb = ta[:-1], tb[:-1]
    if not fa or not fb:
        return True
    return fa[0][0] == fb[0][0]


def normalize_saddle(raw: str) -> str:
    s = unicodedata.normalize("NFKC", raw or "").strip().upper()
    if s.isdigit():
        return str(int(s))
    return s


def parse_foaling(raw: str | None) -> tuple[int | None, int | None]:
    """'2022-09' → (2022, 9)；'2022' → (2022, None)。"""
    if not raw or not raw.strip():
        return None, None
    m = _FOALING_RE.match(raw.strip())
    if not m:
        raise ValueError(f"出生日期須為 YYYY、YYYY-MM 或 YYYY-MM-DD；收到：{raw!r}")
    return int(m.group(1)), (int(m.group(2)) if m.group(2) else None)


def birth_cohort(
    suffix_eff: str,
    home_suffix: str,
    home_birthday_mmdd: str,
    age: int | None,
    on_date: date | None,
    foaling_raw: str | None,
) -> int | None:
    """出生季（C4）：
    - 本地馬：出生年月按官方生日歸季；否則由馬齡＋賽日推算。
    - 外國馬：只用提供的出生年份，不推算。
    推算不到 → None（身份只限該場）。
    """
    year, month = parse_foaling(foaling_raw)
    if suffix_eff == home_suffix:
        bday_month = int(home_birthday_mmdd.split("-")[0])
        if year is not None and month is not None:
            return year if month >= bday_month else year - 1
        if age is not None and on_date is not None:
            return season_start_year(on_date, home_birthday_mmdd) - age
        return None
    return year
