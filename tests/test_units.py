from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from racedeck.hashing import canon_value
from racedeck.importer import content_fingerprint_csv, read_csv_bytes
from racedeck.normalize import birth_cohort, normalize_horse, normalize_person, person_compatible
from racedeck.timeutil import (
    TimeParseError,
    end_of_local_day,
    iso_z,
    local_date_of,
    local_to_utc,
    parse_dt_offset,
    parse_dt_or_date,
    parse_hhmm,
)

pytestmark = pytest.mark.unit
SAST = "Africa/Johannesburg"
HKT = "Asia/Hong_Kong"


def test_offset_required():
    assert iso_z(parse_dt_offset("2026-11-28T21:00:00+08:00")) == "2026-11-28T13:00:00Z"
    assert iso_z(parse_dt_offset("2026-11-28T13:00Z")) == "2026-11-28T13:00:00Z"
    with pytest.raises(TimeParseError):
        parse_dt_offset("2026-11-28 21:00")


def test_hkt_and_sast_to_utc():
    d = date(2026, 11, 28)
    assert iso_z(local_to_utc(d, parse_hhmm("21:20"), HKT)) == "2026-11-28T13:20:00Z"
    assert iso_z(local_to_utc(d, parse_hhmm("15:20"), SAST)) == "2026-11-28T13:20:00Z"


def test_night_meeting_crosses_hk_midnight():
    # 南非 19:00（UTC+2）＝香港翌日 01:00；當地賽日仍是 11-27
    utc = local_to_utc(date(2026, 11, 28), parse_hhmm("01:00"), HKT)
    assert iso_z(utc) == "2026-11-27T17:00:00Z"
    assert local_date_of(utc, SAST) == date(2026, 11, 27)


def test_date_only_is_end_of_local_day():
    dt, only = parse_dt_or_date("2026-11-27", SAST)
    assert only and iso_z(dt) == "2026-11-27T21:59:59Z"
    assert end_of_local_day(date(2026, 11, 27), HKT) == datetime(2026, 11, 27, 15, 59, 59, tzinfo=timezone.utc)


def test_name_normalisation():
    assert normalize_horse("Aladdin's Lamp") == ("ALADDINS LAMP", None)
    assert normalize_horse("ALADDIN’S LAMP") == ("ALADDINS LAMP", None)
    assert normalize_horse("Rule-By Force (aus)") == ("RULE BY FORCE", "AUS")
    assert normalize_horse("Splittheeights", "saf") == ("SPLITTHEEIGHTS", "SAF")
    assert normalize_person("C. Murray") == "C MURRAY"
    assert normalize_person("S Khumalo (2)") == "S KHUMALO"
    assert person_compatible("C MURRAY", "CALLAN MURRAY")
    assert not person_compatible("C MURRAY", "R MURRAY")


def test_birth_cohort_rules():
    # 本地馬：8 月 1 日生日
    assert birth_cohort("SAF", "SAF", "08-01", 4, date(2026, 11, 28), None) == 2022
    assert birth_cohort("SAF", "SAF", "08-01", 4, date(2026, 7, 31), None) == 2021
    assert birth_cohort("SAF", "SAF", "08-01", None, None, "2022-09") == 2022
    assert birth_cohort("SAF", "SAF", "08-01", None, None, "2023-01") == 2022
    assert birth_cohort("SAF", "SAF", "08-01", None, None, "2022") is None
    # 外國馬：只用提供的出生年份，不由馬齡推算
    assert birth_cohort("AUS", "SAF", "08-01", 5, date(2026, 11, 28), None) is None
    assert birth_cohort("GB", "SAF", "08-01", None, None, "2021-04") == 2021


def test_fingerprint_ignores_bom_crlf_and_quotes():
    a = b"saddle_no,horse_name_raw\n1,ALPHA\n2,BRAVO\n"
    b = b'\xef\xbb\xbfsaddle_no,horse_name_raw\r\n"1","ALPHA"\r\n2,BRAVO\r\n\r\n'
    ha, ra, _ = read_csv_bytes(a)
    hb, rb, _ = read_csv_bytes(b)
    assert content_fingerprint_csv("k", "s", ha, ra) == content_fingerprint_csv("k", "s", hb, rb)
    c = b"saddle_no,horse_name_raw\n1,ALPHA\n2,BRAV0\n"
    hc, rc, _ = read_csv_bytes(c)
    assert content_fingerprint_csv("k", "s", ha, ra) != content_fingerprint_csv("k", "s", hc, rc)


def test_canonical_values():
    assert canon_value(None) == "\\N"
    assert canon_value(Decimal("57.50")) == canon_value(Decimal("57.5")) == "57.5"
    assert canon_value(Decimal("60.00")) == "60"
    assert canon_value(datetime(2026, 11, 28, 13, 0)) == "2026-11-28T13:00:00Z"
