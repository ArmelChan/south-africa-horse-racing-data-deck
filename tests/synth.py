"""SYNTHETIC 資料產生器（只作程式測試及示範；全部標明 SYNTHETIC）。

用法：python tests/synth.py examples/synthetic   # 重新產生示範檔
"""

from __future__ import annotations

import copy
import csv
import io
import sys
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfWriter

MEETING = "ZA-SYN-20261017"
LOCAL_DATE = "2026-10-17"
VENUE = "SYNTHETIC PARK"
# 本地場次 → (HKJC 場次, 當地開跑, HKT 開跑, 途程)
RACES = {
    3: (1, "12:30", "18:30", 1200),
    4: (2, "13:05", "19:05", 1400),
    5: (3, "13:40", "19:40", 1600),
    6: (4, "14:15", "20:15", 2000),
}
HORSES = {
    3: ["SYN ALPHA", "SYN BRAVO", "SYN CHARLIE", "SYN DELTA", "SYN ECHO", "SYN FOXTROT", "SYN GOLF", "SYN SILVER ARROW"],
    4: ["SYN HOTEL", "SYN INDIA", "SYN JULIET", "SYN KILO", "SYN LIMA", "SYN MIKE", "SYN NOVEMBER", "SYN OSCAR"],
    5: ["SYN PAPA", "SYN QUEBEC", "SYN ROMEO", "SYN SIERRA", "SYN TANGO", "SYN UNIFORM", "SYN VICTOR", "SYN SILVER ARROW (AUS)"],
    6: ["SYN WHISKEY", "SYN XRAY", "SYN YANKEE", "SYN ZULU", "SYN AMBER", "SYN BLAZE", "SYN CINDER", "SYN DUNE"],
}
# 沒有任何外部資料（往績、評分、統計、觀點）的馬：10 匹
NO_EXTERNAL = {"SYN ECHO", "SYN FOXTROT", "SYN GOLF", "SYN MIKE", "SYN NOVEMBER", "SYN OSCAR", "SYN UNIFORM", "SYN VICTOR", "SYN CINDER", "SYN DUNE"}
JOCKEYS = ["S. SYNTH", "T. TESTER", "M. MOCK", "D. DUMMY", "P. PLACEHOLDER", "F. FAKE", "E. EXAMPLE", "S. SAMPLE"]
TRAINERS = ["A. ARTIFICE", "B. BOGUS", "C. CONTRIVED", "D. DECOY"]

HKJC_V1_CAPTURED = "2026-10-16T20:00:00+08:00"
HKJC_V1_PRINTED = "2026-10-16T18:00:00+08:00"
LOCAL_V1_CAPTURED = "2026-10-16T21:00:00+08:00"
V2_CAPTURED = "2026-10-17T15:00:00+08:00"
AS_OF_1 = "2026-10-17T09:00:00+08:00"
AS_OF_2 = "2026-10-17T16:00:00+08:00"

HKJC_HEADER = [
    "pdf_ref", "pdf_page", "hk_meeting_date", "hkjc_simulcast_code", "hkjc_race_no", "venue_raw", "post_date_hkt",
    "post_time_hkt", "distance_m", "local_race_no", "saddle_no", "horse_name_raw", "horse_name_zh_raw", "age",
    "foaling_date", "draw", "weight_raw", "weight_unit", "jockey_raw", "trainer_raw", "status", "status_raw",
    "captured_at", "published_at", "evidence_grade", "evidence_ref", "source_locator",
]
LOCAL_HEADER = [
    "venue_raw", "local_date", "local_race_no", "post_time_local", "distance_m", "surface_raw", "course_raw", "class_raw",
    "race_name_raw", "saddle_no", "horse_name_raw", "age", "foaling_date", "sex_raw", "draw", "weight_raw", "weight_unit",
    "jockey_raw", "trainer_raw", "merit_rating_raw", "status", "captured_at", "source_locator",
]


def kg_to_lb(kg: float) -> int:
    return round(kg / 0.45359237)


@dataclass
class Runner:
    race: int
    saddle: int
    name: str
    age: int
    foaling: str
    draw: int
    weight_kg: float
    jockey: str
    trainer: str
    mr: str
    status: str = "RUNNER"


def base_runners() -> list[Runner]:
    out = []
    for race, names in HORSES.items():
        for i, name in enumerate(names, start=1):
            foaling = "2021-10" if "(AUS)" in name else ""
            mr = "" if name in NO_EXTERNAL else str(60 + (race * 3 + i * 2) % 30)
            out.append(
                Runner(
                    race=race, saddle=i, name=name, age=4, foaling=foaling, draw=((i * 3) % 8) + 1,
                    weight_kg=60.0 - (i - 1) * 0.5, jockey=JOCKEYS[(i + race) % 8], trainer=TRAINERS[(i + race) % 4], mr=mr,
                )
            )
    return out


def _csv(header: list[str], rows: list[dict], crlf: bool = False, bom: bool = True) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n" if crlf else "\n")
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "") for h in header])
    data = buf.getvalue().encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if bom else data


def make_pdf(title: str, pages: int = 4) -> bytes:
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=595, height=842)
    w.add_metadata({"/Title": title, "/Producer": "racedeck SYNTHETIC generator"})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


@dataclass
class Dataset:
    root: Path
    files: dict[str, Path] = field(default_factory=dict)

    def path(self, key: str) -> Path:
        return self.files[key]


def hkjc_rows(runners: list[Runner], pdf_name: str, captured: str, published: str | None, grade: str | None, ref: str | None,
              local_no_for: set[int] = frozenset({3, 4})) -> list[dict]:
    rows = []
    for r in runners:
        hk_no, _, hkt, dist = RACES[r.race]
        rows.append(
            {
                "pdf_ref": pdf_name, "pdf_page": hk_no, "hk_meeting_date": LOCAL_DATE, "hkjc_simulcast_code": "S1",
                "hkjc_race_no": hk_no, "venue_raw": VENUE, "post_date_hkt": LOCAL_DATE, "post_time_hkt": hkt,
                "distance_m": dist, "local_race_no": r.race if r.race in local_no_for else "", "saddle_no": r.saddle,
                "horse_name_raw": r.name, "horse_name_zh_raw": f"合成馬{r.race}{r.saddle:02d}", "age": r.age, "foaling_date": r.foaling,
                "draw": r.draw, "weight_raw": kg_to_lb(r.weight_kg), "weight_unit": "LB",
                "jockey_raw": r.jockey.replace(". ", " "), "trainer_raw": r.trainer, "status": r.status,
                "status_raw": "退出" if r.status == "SCRATCHED" else "", "captured_at": captured,
                "published_at": published or "", "evidence_grade": grade or "", "evidence_ref": ref or "", "source_locator": "",
            }
        )
    return rows


def local_rows(runners: list[Runner], captured: str) -> list[dict]:
    rows = []
    for r in runners:
        _, lt, _, dist = RACES[r.race]
        rows.append(
            {
                "venue_raw": VENUE, "local_date": LOCAL_DATE, "local_race_no": r.race, "post_time_local": lt, "distance_m": dist,
                "surface_raw": "Turf", "course_raw": "Synthetic Standside", "class_raw": f"SYN MR {70 + r.race} Handicap",
                "race_name_raw": f"SYNTHETIC RACE {r.race}", "saddle_no": r.saddle, "horse_name_raw": r.name.replace(" (AUS)", ""),
                "age": r.age, "foaling_date": r.foaling, "sex_raw": "G", "draw": r.draw, "weight_raw": f"{r.weight_kg:.1f}",
                "weight_unit": "KG", "jockey_raw": r.jockey, "trainer_raw": r.trainer, "merit_rating_raw": r.mr,
                "status": r.status, "captured_at": captured, "source_locator": f"SYNTHETIC local card race {r.race}",
            }
        )
    # 本地官方以後綴欄標示外國馬
    return rows


LOCAL_HEADER_FULL = LOCAL_HEADER + ["country_suffix"]


def _with_suffix(rows: list[dict], runners: list[Runner]) -> list[dict]:
    for row, r in zip(rows, runners):
        row["country_suffix"] = "AUS" if "(AUS)" in r.name else ""
    return rows


PP_HEADER = [
    "horse_name_raw", "country_suffix", "anchor_race_id", "anchor_saddle_no", "age_at_run", "foaling_date", "run_venue_raw",
    "run_local_date", "run_race_no", "run_post_time_local", "distance_m", "surface_raw", "going_raw", "class_raw",
    "finish_pos_raw", "field_size", "margin_raw", "weight_raw", "weight_unit", "draw", "jockey_raw", "trainer_raw",
    "official_rating_at_run_raw", "source_locator", "published_at", "evidence_grade", "evidence_ref", "captured_at",
]


def pp_official_rows() -> list[dict]:
    rows = []
    # SYN ALPHA：7 次往績（只列 5 次）
    dates = ["2026-04-11", "2026-05-09", "2026-06-13", "2026-07-11", "2026-08-15", "2026-09-12", "2026-10-03"]
    for i, d in enumerate(dates):
        rows.append(_pp("SYN ALPHA", d, 1200 + (i % 3) * 200, str((i % 6) + 1), age=4 if d >= "2026-08-01" else 3))
    # SYN CHARLIE：3 次
    for i, d in enumerate(["2026-08-22", "2026-09-19", "2026-10-03"]):
        rows.append(_pp("SYN CHARLIE", d, 1200, str(i + 2), age=4))
    # 同名馬 SYN SILVER ARROW（本地、出生季 2022）：有馬齡 → 可按身份鍵連結
    rows.append(_pp("SYN SILVER ARROW", "2026-09-26", 1200, "2", age=4))
    # 同名但不同出生季（2017）→ 不連結
    rows.append(_pp("SYN SILVER ARROW", "2026-09-05", 1600, "7", age=9))
    # 其他有外部資料的馬各一次
    for race, names in HORSES.items():
        for n in names:
            if n in NO_EXTERNAL or n in {"SYN ALPHA", "SYN CHARLIE"} or "SILVER" in n:
                continue
            rows.append(_pp(n, "2026-09-27", 1400, "3", age=4))
    return rows


def _pp(name, date, dist, pos, age=None, venue=VENUE, race_no=2, published=None, captured=None, anchor=None, suffix=""):
    r = {
        "horse_name_raw": name, "country_suffix": suffix, "anchor_race_id": anchor[0] if anchor else "",
        "anchor_saddle_no": anchor[1] if anchor else "", "age_at_run": age if age is not None else "", "foaling_date": "",
        "run_venue_raw": venue, "run_local_date": date, "run_race_no": race_no, "run_post_time_local": "13:00",
        "distance_m": dist, "surface_raw": "Turf", "going_raw": "Good", "class_raw": "SYN Handicap", "finish_pos_raw": pos,
        "field_size": 10, "margin_raw": "1.5", "weight_raw": "58.0", "weight_unit": "KG", "draw": 4, "jockey_raw": "S. SYNTH",
        "trainer_raw": "A. ARTIFICE", "official_rating_at_run_raw": "70", "source_locator": f"SYNTHETIC results {date}",
        "published_at": published or f"{date}T20:00:00+02:00", "evidence_grade": "E3",
        "evidence_ref": "SYNTHETIC 賽果頁印明公布時間", "captured_at": captured or "2026-10-16T21:30:00+08:00",
    }
    return r


def pp_media_rows() -> list[dict]:
    rows = []
    # 錨點往績（形式指南按目標馬排列）
    rows.append(_pp("SYN DELTA", "2026-08-29", 1200, "4", anchor=(f"{MEETING}-R03", "4"), published="2026-10-15T10:00:00+02:00"))
    # 與官方同馬同日但名次不同 → PP_VALUE_MISMATCH（官方為主）
    rows.append(_pp("SYN CHARLIE", "2026-10-03", 1200, "9", age=4, published="2026-10-15T10:00:00+02:00"))
    # 同名馬：無馬齡 → PROPOSED（不連結）
    rows.append(_pp("SYN SILVER ARROW", "2026-08-08", 1400, "5", age=None, published="2026-10-15T10:00:00+02:00"))
    # 同名 (AUS)：無出生年份 → 對 (AUS) 目標馬只屬候選
    rows.append(_pp("SYN SILVER ARROW (AUS)", "2026-08-15", 1600, "1", age=None, published="2026-10-15T10:00:00+02:00"))
    # 目標場次本身（賽後公布）→ 不得入快照
    rows.append(_pp("SYN ALPHA", LOCAL_DATE, 1200, "1", age=4, race_no=3, published="2026-10-17T20:30:00+08:00",
                    captured="2026-10-17T21:00:00+08:00"))
    for r in rows:
        r["evidence_grade"] = "E3"
        r["evidence_ref"] = "SYNTHETIC 媒體頁印明公布時間"
    return rows


OBS_HEADER = [
    "entity_type", "race_id", "saddle_no", "horse_name_raw", "person_name_raw", "field", "value_raw", "value_unit",
    "rating_system", "event_at", "source_locator", "published_at", "evidence_grade", "evidence_ref", "captured_at",
]


def obs_rows() -> list[dict]:
    rows = []
    for race, names in HORSES.items():
        for i, n in enumerate(names, start=1):
            if n in NO_EXTERNAL:
                continue
            rows.append(_obs("RUNNER", race, i, n, "commercial_rating", str(80 + i), "SYN_RTG", "2026-10-16T10:00:00+02:00"))
            rows.append(_obs("RUNNER", race, i, n, "odds", f"{i + 1}/1", "SYN_MORNING_LINE", "2026-10-16T10:00:00+02:00"))
    # 截止 1 之後、截止 2 之前公布的評分
    rows.append(_obs("RUNNER", 3, 1, "SYN ALPHA", "commercial_rating", "99", "SYN_RTG", "2026-10-17T12:00:00+08:00"))
    # 沒有公布及擷取時間 → 無法證明可用，不入快照
    nul = _obs("RUNNER", 3, 2, "SYN BRAVO", "commercial_rating", "55", "SYN_RTG", None)
    nul["captured_at"] = ""
    rows.append(nul)
    rows.append(_obs("RUNNER", 3, 1, "SYN ALPHA", "media_comment", "SYNTHETIC：近況穩定", None, "2026-10-16T12:00:00+02:00"))
    return rows


def _obs(et, race, saddle, name, fld, value, system, published):
    return {
        "entity_type": et, "race_id": f"{MEETING}-R{race:02d}", "saddle_no": saddle, "horse_name_raw": name,
        "person_name_raw": "", "field": fld, "value_raw": value, "value_unit": "", "rating_system": system or "",
        "event_at": "", "source_locator": "SYNTHETIC 媒體評分表", "published_at": published or "",
        "evidence_grade": "E3" if published else "", "evidence_ref": "SYNTHETIC 頁面印明時間" if published else "",
        "captured_at": "2026-10-17T13:00:00+08:00" if published and published.startswith("2026-10-17") else (
            "2026-10-16T22:00:00+08:00" if published else ""),
    }


STATS_HEADER = [
    "subject_type", "jockey_name_raw", "trainer_name_raw", "definition_key", "period_label_raw", "period_start", "period_end",
    "starts", "wins", "places", "win_pct_raw", "scope_raw", "source_locator", "published_at", "evidence_grade", "evidence_ref",
    "captured_at",
]


def stats_rows() -> list[dict]:
    base = {"source_locator": "SYNTHETIC 統計表", "published_at": "2026-10-16T09:00:00+02:00", "evidence_grade": "E3",
            "evidence_ref": "SYNTHETIC 頁面印明時間", "captured_at": "2026-10-16T22:00:00+08:00", "scope_raw": "", "places": ""}
    return [
        {**base, "subject_type": "JOCKEY", "jockey_name_raw": "S. SYNTH", "trainer_name_raw": "", "definition_key": "SYN_SEASON_ALL",
         "period_label_raw": "2026/27 season", "period_start": "2026-08-01", "period_end": "2026-10-15", "starts": 40, "wins": 7, "win_pct_raw": "17.5%"},
        {**base, "subject_type": "JOCKEY", "jockey_name_raw": "S. SYNTH", "trainer_name_raw": "", "definition_key": "SYN_LAST30D",
         "period_label_raw": "last 30 days", "period_start": "", "period_end": "", "starts": 12, "wins": 3, "win_pct_raw": "25%"},
        {**base, "subject_type": "TRAINER", "jockey_name_raw": "", "trainer_name_raw": "B. BOGUS", "definition_key": "SYN_SEASON_ALL",
         "period_label_raw": "2026/27 season", "period_start": "2026-08-01", "period_end": "2026-10-15", "starts": 25, "wins": 4, "win_pct_raw": "16%"},
        {**base, "subject_type": "JOCKEY", "jockey_name_raw": "Samuel Synth", "trainer_name_raw": "", "definition_key": "SYN_SEASON_ALL",
         "period_label_raw": "2026/27 season", "period_start": "2026-08-01", "period_end": "2026-10-15", "starts": 40, "wins": 7, "win_pct_raw": "17.5%"},
    ]


RESULTS_HEADER = ["race_id", "saddle_no", "horse_name_raw", "finish_pos_raw", "margin_raw", "captured_at", "published_at",
                  "evidence_grade", "evidence_ref", "source_locator"]


def results_rows() -> list[dict]:
    return [
        {"race_id": f"{MEETING}-R03", "saddle_no": i, "horse_name_raw": n, "finish_pos_raw": str(i), "margin_raw": "",
         "captured_at": "2026-10-17T21:45:00+08:00", "published_at": "2026-10-17T21:30:00+08:00", "evidence_grade": "E3",
         "evidence_ref": "SYNTHETIC 賽果頁", "source_locator": "SYNTHETIC results R3"}
        for i, n in enumerate(HORSES[3], start=1)
    ]


ACQ_HEADER = ["file_name", "file_sha256", "file_sha1_b32", "method", "url", "fetched_at", "http_status", "last_modified_raw",
              "printed_issue_time", "printed_issue_locator", "notes"]


def write_dataset(out: Path, *, runners_v1: list[Runner] | None = None, local_mutator=None, hkjc_mutator=None) -> Dataset:
    """寫出整套 SYNTHETIC 檔案；mutator 可修改列以製造衝突變體。"""
    import hashlib
    import base64

    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    ds = Dataset(out)
    rv1 = runners_v1 or base_runners()
    rv2 = copy.deepcopy(rv1)
    for r in rv2:
        if r.name == "SYN BRAVO":
            r.status = "SCRATCHED"

    def put(key: str, name: str, data: bytes) -> Path:
        p = out / name
        p.write_bytes(data)
        ds.files[key] = p
        return p

    pdf1 = put("pdf_v1", "SYNTHETIC_hkjc_card_20261017_v1.pdf", make_pdf("SYNTHETIC HKJC racecard 2026-10-17 v1"))
    pdf2 = put("pdf_v2", "SYNTHETIC_hkjc_card_20261017_v2.pdf", make_pdf("SYNTHETIC HKJC racecard 2026-10-17 v2"))
    acq = []
    for p, fetched, printed in ((pdf1, HKJC_V1_CAPTURED, HKJC_V1_PRINTED), (pdf2, V2_CAPTURED, "")):
        data = p.read_bytes()
        acq.append(
            {
                "file_name": p.name, "file_sha256": hashlib.sha256(data).hexdigest(),
                "file_sha1_b32": base64.b32encode(hashlib.sha1(data).digest()).decode(), "method": "UPLOAD", "url": "",
                "fetched_at": fetched, "http_status": "", "last_modified_raw": "", "printed_issue_time": printed,
                "printed_issue_locator": "p1 頁首（SYNTHETIC）" if printed else "", "notes": "SYNTHETIC",
            }
        )
    put("acq", "SYNTHETIC_acquisition_log.csv", _csv(ACQ_HEADER, acq))
    h1 = hkjc_rows(rv1, pdf1.name, HKJC_V1_CAPTURED, HKJC_V1_PRINTED, "E3", "E3 文件印明 p1 頁首（SYNTHETIC）")
    if hkjc_mutator:
        hkjc_mutator(h1)
    put("hkjc_v1", "SYNTHETIC_hkjc_racecard_20261017_v1.csv", _csv(HKJC_HEADER, h1))
    put("hkjc_v2", "SYNTHETIC_hkjc_racecard_20261017_v2.csv", _csv(HKJC_HEADER, hkjc_rows(rv2, pdf2.name, V2_CAPTURED, None, None, None)))
    l1 = _with_suffix(local_rows(rv1, LOCAL_V1_CAPTURED), rv1)
    if local_mutator:
        local_mutator(l1)
    put("local_v1", "SYNTHETIC_local_racecard_20261017_v1.csv", _csv(LOCAL_HEADER_FULL, l1))
    put("local_v2", "SYNTHETIC_local_racecard_20261017_v2.csv", _csv(LOCAL_HEADER_FULL, _with_suffix(local_rows(rv2, V2_CAPTURED), rv2)))
    put("pp_official", "SYNTHETIC_pp_official.csv", _csv(PP_HEADER, pp_official_rows()))
    put("pp_media", "SYNTHETIC_pp_media.csv", _csv(PP_HEADER, pp_media_rows()))
    put("obs", "SYNTHETIC_observations.csv", _csv(OBS_HEADER, obs_rows()))
    put("stats", "SYNTHETIC_connection_stats.csv", _csv(STATS_HEADER, stats_rows()))
    put("results", "SYNTHETIC_target_results_20261017.csv", _csv(RESULTS_HEADER, results_rows()))
    plan_v1 = [
        ("acquisition_log", "SYN_ACQ", "SYNTHETIC_acquisition_log.csv"),
        ("hkjc_pdf", "SYN_HKJC", pdf1.name),
        ("hkjc_racecard", "SYN_HKJC", "SYNTHETIC_hkjc_racecard_20261017_v1.csv"),
        ("local_racecard", "SYN_LOCAL", "SYNTHETIC_local_racecard_20261017_v1.csv"),
        ("past_performances", "SYN_LOCAL", "SYNTHETIC_pp_official.csv"),
        ("past_performances", "SYN_MEDIA_A", "SYNTHETIC_pp_media.csv"),
        ("observations", "SYN_MEDIA_A", "SYNTHETIC_observations.csv"),
        ("connection_stats", "SYN_MEDIA_A", "SYNTHETIC_connection_stats.csv"),
    ]
    plan_v2 = [
        ("hkjc_pdf", "SYN_HKJC", pdf2.name),
        ("hkjc_racecard", "SYN_HKJC", "SYNTHETIC_hkjc_racecard_20261017_v2.csv"),
        ("local_racecard", "SYN_LOCAL", "SYNTHETIC_local_racecard_20261017_v2.csv"),
        ("target_results", "SYN_LOCAL", "SYNTHETIC_target_results_20261017.csv"),
    ]
    put("plan_v1", "import_plan_v1.csv", _csv(["kind", "source_id", "path"], [dict(zip(["kind", "source_id", "path"], p)) for p in plan_v1]))
    put("plan_v2", "import_plan_v2.csv", _csv(["kind", "source_id", "path"], [dict(zip(["kind", "source_id", "path"], p)) for p in plan_v2]))
    return ds


def conflict_local_mutator(rows: list[dict]) -> None:
    """途程不符（R3）＋ R4 4 號馬名不同。"""
    for r in rows:
        if r["local_race_no"] == 3:
            r["distance_m"] = 1400
        if r["local_race_no"] == 4 and r["saddle_no"] == 4:
            r["horse_name_raw"] = "SYN KILOWATT"


def write_conflict_example(out: Path) -> None:
    ds = write_dataset(out, local_mutator=conflict_local_mutator)
    conflict_local = out / "SYNTHETIC_local_racecard_20261017_conflict.csv"
    conflict_local.write_bytes(ds.path("local_v1").read_bytes())
    plan = [
        ("acquisition_log", "SYN_ACQ", "SYNTHETIC_acquisition_log.csv"),
        ("hkjc_pdf", "SYN_HKJC", "SYNTHETIC_hkjc_card_20261017_v1.pdf"),
        ("hkjc_racecard", "SYN_HKJC", "SYNTHETIC_hkjc_racecard_20261017_v1.csv"),
        ("local_racecard", "SYN_LOCAL", conflict_local.name),
    ]
    (out / "import_plan_conflict.csv").write_bytes(
        _csv(["kind", "source_id", "path"], [dict(zip(["kind", "source_id", "path"], p)) for p in plan])
    )


def write_examples(out: Path) -> None:
    out = Path(out)
    tmp = out / "_conflict_tmp"
    write_conflict_example(tmp)
    (out / "SYNTHETIC_local_racecard_20261017_conflict.csv").write_bytes((tmp / "SYNTHETIC_local_racecard_20261017_conflict.csv").read_bytes())
    for p in tmp.iterdir():
        p.unlink()
    tmp.rmdir()
    write_dataset(out)
    plan = [
        ("acquisition_log", "SYN_ACQ", "SYNTHETIC_acquisition_log.csv"),
        ("hkjc_pdf", "SYN_HKJC", "SYNTHETIC_hkjc_card_20261017_v1.pdf"),
        ("hkjc_racecard", "SYN_HKJC", "SYNTHETIC_hkjc_racecard_20261017_v1.csv"),
        ("local_racecard", "SYN_LOCAL", "SYNTHETIC_local_racecard_20261017_conflict.csv"),
    ]
    (out / "import_plan_conflict.csv").write_bytes(
        _csv(["kind", "source_id", "path"], [dict(zip(["kind", "source_id", "path"], p)) for p in plan])
    )


if __name__ == "__main__":
    write_examples(Path(sys.argv[1]))
    print(f"SYNTHETIC examples written to {sys.argv[1]}")
