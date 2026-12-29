"""按截止時間篩選（全部以 UTC）。

- 排位表：每（來源、場次）取 available_at ≤ as_of 的最新版本。
- 往績／觀測／統計：available_at ≤ as_of；available_at 為 NULL 一律排除。
- as_of 為 None：用全部資料（只供 validate 的全庫核對；不用於快照）。
本模組不讀 race_results。
"""

from __future__ import annotations

from datetime import datetime

import duckdb

from racedeck.conflicts import Conflict
from racedeck.db import fetch_dicts
from racedeck.hashing import canonical_json
from racedeck.timeutil import to_db

_RACE_CMP = (
    "race_id", "venue_code", "local_date", "local_race_no", "post_time_utc", "hkjc_simulcast_code",
    "hkjc_race_no", "distance_m", "surface_raw", "course_raw", "class_raw", "race_name_raw",
)
_RUNNER_CMP = (
    "saddle_no_raw", "horse_name_raw", "country_suffix", "age", "draw", "weight_raw", "weight_unit",
    "jockey_raw", "trainer_raw", "status", "status_raw", "birth_cohort", "source_horse_id", "horse_name_zh_raw",
    "sex_raw", "colour_raw", "sire_raw", "dam_raw", "apprentice_claim_raw",
)


def _filter(as_of: datetime | None) -> tuple[str, list]:
    if as_of is None:
        return "", []
    return " WHERE available_at_utc IS NOT NULL AND available_at_utc <= ?", [to_db(as_of)]


def load_rows(con: duckdb.DuckDBPyConnection, table: str, as_of: datetime | None) -> list[dict]:
    if table not in {"past_performances", "observations", "connection_stats"}:
        raise ValueError(f"不支援的表：{table}")
    where, params = _filter(as_of)
    return fetch_dicts(con, f"SELECT * FROM {table}{where}", params)


def _version_signature(race: dict, runners: list[dict]) -> str:
    return canonical_json(
        {
            "race": {k: race.get(k) for k in _RACE_CMP},
            "runners": sorted(
                ({k: r.get(k) for k in _RUNNER_CMP} for r in runners),
                key=lambda d: canonical_json(d),
            ),
        }
    )


def racecard_versions(
    con: duckdb.DuckDBPyConnection, as_of: datetime | None, tiers: dict[str, str]
) -> tuple[dict[tuple[str, str], dict], list[Conflict]]:
    """回傳 {(source_id, race_key_src): {"race", "runners", "tier", "previous"}} 及版本衝突。"""
    where, params = _filter(as_of)
    races = fetch_dicts(con, f"SELECT * FROM races{where}", params)
    runners = fetch_dicts(con, f"SELECT * FROM runners{where}", params)
    by_race_row: dict[str, list[dict]] = {}
    for r in runners:
        by_race_row.setdefault(r["race_row_id"], []).append(r)
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in races:
        groups.setdefault((r["source_id"], r["race_key_src"]), []).append(r)
    out: dict[tuple[str, str], dict] = {}
    conflicts: list[Conflict] = []
    for key, items in groups.items():
        items.sort(key=lambda r: (r["available_at_utc"] or datetime.min, r["source_file_id"]))
        latest_ts = items[-1]["available_at_utc"]
        latest = [r for r in items if r["available_at_utc"] == latest_ts]
        chosen = latest[0]
        if len(latest) > 1:
            sigs = {_version_signature(r, by_race_row.get(r["race_row_id"], [])) for r in latest}
            if len(sigs) > 1:
                conflicts.append(
                    Conflict(
                        "VERSION_TIE",
                        chosen.get("race_id") or chosen["race_key_src"],
                        key[1],
                        "available_at_utc",
                        latest[0]["source_file_id"],
                        latest[1]["source_file_id"],
                        src_a=key[0],
                        src_b=key[0],
                        message="同一來源兩個版本可用時間相同但內容不同，無法判斷哪個是最新",
                        extra={"source_files": {r["source_file_id"] for r in latest}},
                    )
                )
        older = [r for r in items if r["available_at_utc"] != latest_ts]
        out[key] = {
            "race": chosen,
            "runners": sorted(by_race_row.get(chosen["race_row_id"], []), key=lambda r: (r["row_no"], r["runner_row_id"])),
            "tier": tiers.get(key[0], "UNKNOWN"),
            "previous": (
                {
                    "race": older[-1],
                    "runners": by_race_row.get(older[-1]["race_row_id"], []),
                }
                if older
                else None
            ),
        }
    return out, conflicts
