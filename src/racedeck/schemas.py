"""CSV 匯入範本欄位規格（範本、驗證、文件共用同一定義）。"""

from __future__ import annotations

from dataclasses import dataclass

STATUS_VALUES = ("RUNNER", "SCRATCHED", "RESERVE")
EVIDENCE_GRADES = ("E1", "E2", "E3", "E4")
WEIGHT_UNITS = ("KG", "LB")
ENTITY_TYPES = ("RUNNER", "HORSE", "JOCKEY", "TRAINER", "RACE")
SUBJECT_TYPES = ("JOCKEY", "TRAINER", "JOCKEY_TRAINER")
DECISION_TYPES = ("ALIAS_CONFIRM", "ALIAS_REJECT", "CONFLICT_ACCEPT_SOURCE")
ACQ_METHODS = ("HTTP_GET", "UPLOAD")


@dataclass(frozen=True)
class Col:
    name: str
    ctype: str  # str | int | decimal | date | hhmm | dt | dt_or_date | enum
    required: bool = False
    enum: tuple[str, ...] = ()
    desc: str = ""


def _prov(captured_required: bool, with_pdf: bool = True) -> list[Col]:
    cols = []
    if with_pdf:
        cols += [
            Col("pdf_ref", "str", desc="已匯入 PDF 的原檔名或 12 位以上 sha256 前綴"),
            Col("pdf_page", "int", desc="PDF 頁碼（1 起）"),
        ]
    cols += [
        Col("source_locator", "str", desc="原文定位（頁碼、表格、段落、網址）"),
        Col("published_at", "dt_or_date", desc="來源公布時間；必須附證據等級及出處"),
        Col("captured_at", "dt", required=captured_required, desc="實際擷取時間（不得倒填）"),
        Col("evidence_grade", "enum", enum=EVIDENCE_GRADES, desc="published_at 的證據等級 E1–E4"),
        Col("evidence_ref", "str", desc="證據出處"),
    ]
    return cols


KINDS: dict[str, list[Col]] = {
    "hkjc_racecard": [
        Col("pdf_ref", "str", True, desc="HKJC PDF 原檔名或 sha256 前綴"),
        Col("pdf_page", "int", True),
        Col("hk_meeting_date", "date", True),
        Col("hkjc_simulcast_code", "str", True, desc="HKJC 轉播場次代號，例如 S2"),
        Col("hkjc_race_no", "int", True),
        Col("venue_raw", "str", True),
        Col("post_date_hkt", "date", True, desc="開跑的香港日曆日期"),
        Col("post_time_hkt", "hhmm", True),
        Col("distance_m", "int", True),
        Col("saddle_no", "str", True),
        Col("horse_name_raw", "str", True),
        Col("status", "enum", True, STATUS_VALUES),
        Col("local_race_no", "int", desc="PDF 有印本地場次號才填"),
        Col("surface_raw", "str"),
        Col("course_raw", "str"),
        Col("class_raw", "str"),
        Col("race_name_raw", "str"),
        Col("horse_name_zh_raw", "str"),
        Col("country_suffix", "str"),
        Col("age", "int"),
        Col("foaling_date", "str"),
        Col("sex_raw", "str"),
        Col("draw", "int"),
        Col("weight_raw", "str"),
        Col("weight_unit", "enum", enum=WEIGHT_UNITS),
        Col("jockey_raw", "str"),
        Col("trainer_raw", "str"),
        Col("status_raw", "str"),
    ]
    + _prov(True, with_pdf=False),
    "local_racecard": [
        Col("venue_raw", "str", True),
        Col("local_date", "date", True),
        Col("local_race_no", "int", True),
        Col("post_time_local", "hhmm", True),
        Col("distance_m", "int", True),
        Col("saddle_no", "str", True),
        Col("horse_name_raw", "str", True),
        Col("status", "enum", True, STATUS_VALUES),
        Col("surface_raw", "str"),
        Col("course_raw", "str"),
        Col("class_raw", "str"),
        Col("race_name_raw", "str"),
        Col("country_suffix", "str"),
        Col("age", "int"),
        Col("foaling_date", "str"),
        Col("sex_raw", "str"),
        Col("colour_raw", "str"),
        Col("sire_raw", "str"),
        Col("dam_raw", "str"),
        Col("draw", "int"),
        Col("weight_raw", "str"),
        Col("weight_unit", "enum", enum=WEIGHT_UNITS),
        Col("apprentice_claim_raw", "str"),
        Col("jockey_raw", "str"),
        Col("trainer_raw", "str"),
        Col("merit_rating_raw", "str", desc="官方評分原文（寫入 observations.official_rating）"),
        Col("status_raw", "str"),
        Col("source_horse_id", "str"),
    ]
    + _prov(True),
    "past_performances": [
        Col("horse_name_raw", "str", True),
        Col("run_venue_raw", "str", True),
        Col("run_local_date", "date", True),
        Col("distance_m", "int", True),
        Col("finish_pos_raw", "str", True),
        Col("anchor_race_id", "str", desc="錨點：目標 race_id（與 anchor_saddle_no 成對）"),
        Col("anchor_saddle_no", "str"),
        Col("source_horse_id", "str"),
        Col("country_suffix", "str"),
        Col("foaling_date", "str"),
        Col("age_at_run", "int"),
        Col("run_race_no", "int"),
        Col("run_post_time_local", "hhmm"),
        Col("surface_raw", "str"),
        Col("course_raw", "str"),
        Col("going_raw", "str"),
        Col("class_raw", "str"),
        Col("field_size", "int"),
        Col("margin_raw", "str"),
        Col("weight_raw", "str"),
        Col("weight_unit", "enum", enum=WEIGHT_UNITS),
        Col("draw", "int"),
        Col("jockey_raw", "str"),
        Col("trainer_raw", "str"),
        Col("official_rating_at_run_raw", "str"),
        Col("race_time_raw", "str"),
        Col("sp_raw", "str"),
        Col("comment_raw", "str"),
    ]
    + _prov(False),
    "observations": [
        Col("entity_type", "enum", True, ENTITY_TYPES),
        Col("field", "str", True),
        Col("value_raw", "str", True),
        Col("race_id", "str"),
        Col("saddle_no", "str"),
        Col("horse_name_raw", "str"),
        Col("person_name_raw", "str"),
        Col("country_suffix", "str"),
        Col("foaling_date", "str"),
        Col("source_horse_id", "str"),
        Col("value_unit", "str"),
        Col("rating_system", "str"),
        Col("event_at", "dt_or_date"),
    ]
    + _prov(False),
    "connection_stats": [
        Col("subject_type", "enum", True, SUBJECT_TYPES),
        Col("definition_key", "str", True),
        Col("starts", "int", True),
        Col("wins", "int", True),
        Col("jockey_name_raw", "str"),
        Col("trainer_name_raw", "str"),
        Col("period_label_raw", "str"),
        Col("period_start", "date"),
        Col("period_end", "date"),
        Col("places", "int"),
        Col("win_pct_raw", "str"),
        Col("scope_raw", "str"),
    ]
    + _prov(False),
    "target_results": [
        Col("race_id", "str", True),
        Col("saddle_no", "str", True),
        Col("horse_name_raw", "str", True),
        Col("finish_pos_raw", "str", True),
        Col("margin_raw", "str"),
        Col("race_time_raw", "str"),
        Col("sp_raw", "str"),
    ]
    + _prov(True, with_pdf=False),
    "manual_decisions": [
        Col("decision_type", "enum", False, DECISION_TYPES, desc="空白＝未處理，略過"),
        Col("target_key", "str", desc="alias_key 或 conflict_id"),
        Col("internal_id", "str", desc="ALIAS_CONFIRM 必填"),
        Col("chosen_source_id", "str", desc="CONFLICT_ACCEPT_SOURCE 必填"),
        Col("reviewer", "str"),
        Col("reviewed_at", "dt"),
        Col("note", "str"),
    ],
    "acquisition_log": [
        Col("file_name", "str", True, desc="存檔檔名"),
        Col("file_sha256", "str", True),
        Col("method", "enum", True, ACQ_METHODS),
        Col("fetched_at", "dt", True, desc="實際擷取時間（下載完成或首次見到上傳檔）"),
        Col("file_sha1_b32", "str", desc="Wayback digest 比對用"),
        Col("url", "str"),
        Col("http_status", "int"),
        Col("last_modified_raw", "str"),
        Col("etag", "str"),
        Col("content_type", "str"),
        Col("content_length", "int"),
        Col("wayback_timestamp", "str", desc="14 位數字 YYYYMMDDhhmmss"),
        Col("wayback_digest", "str"),
        Col("wayback_url", "str"),
        Col("printed_issue_time", "dt", desc="E3：文件印明的發出時間"),
        Col("printed_issue_locator", "str"),
        Col("user_record_time", "dt", desc="E4：截止前取得原件的可核實紀錄時間"),
        Col("user_record_ref", "str"),
        Col("notes", "str"),
    ],
    "import_plan": [
        Col("kind", "str", True),
        Col("source_id", "str", True),
        Col("path", "str", True, desc="相對於計劃檔"),
    ],
}

PDF_KINDS = ("hkjc_pdf", "local_pdf")
CSV_KINDS = tuple(k for k in KINDS if k != "import_plan")
ALL_KINDS = PDF_KINDS + CSV_KINDS


def template_header(kind: str) -> list[str]:
    return [c.name for c in KINDS[kind]]
