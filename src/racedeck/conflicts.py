"""衝突代碼、嚴重度、人工決議及凍結閘門。"""

from __future__ import annotations

from dataclasses import dataclass, field

import duckdb

from racedeck.db import fetch_dicts
from racedeck.hashing import short_hash

# code: (類別, 嚴重度, 可用的解除決議)
CATALOG: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "RACE_UNVERIFIED": ("賽事身份", "CRITICAL", ()),
    "RACE_MAP_AMBIGUOUS": ("賽事身份", "CRITICAL", ()),
    "RACE_FIELD_MISMATCH": ("賽事身份", "CRITICAL", ("CONFLICT_ACCEPT_SOURCE",)),
    "TARGET_CARD_UNPROVEN": ("出賽名單", "CRITICAL", ()),
    "HORSE_NAME_MISMATCH": ("馬匹配對", "CRITICAL", ("ALIAS_CONFIRM", "CONFLICT_ACCEPT_SOURCE")),
    "HORSE_ID_COLLISION": ("馬匹配對", "CRITICAL", ()),
    "RUNNER_SET_MISMATCH": ("出賽名單", "CRITICAL", ("CONFLICT_ACCEPT_SOURCE",)),
    "RUNNER_SADDLE_MISMATCH": ("出賽名單", "CRITICAL", ("CONFLICT_ACCEPT_SOURCE",)),
    "RUNNER_STATUS_MISMATCH": ("出賽名單", "CRITICAL", ("CONFLICT_ACCEPT_SOURCE",)),
    "RUNNER_DUPLICATE": ("出賽名單", "CRITICAL", ()),
    "VERSION_TIE": ("出賽名單", "CRITICAL", ()),
    "DECISION_CONFLICT": ("人工決議", "CRITICAL", ()),
    "FIELD_VALUE_MISMATCH": ("官方欄位", "WARNING", ()),
    "PP_VALUE_MISMATCH": ("歷史賽果", "WARNING", ()),
    "ALIAS_PENDING": ("馬匹配對", "WARNING", ("ALIAS_CONFIRM", "ALIAS_REJECT")),
    "RUNNER_DROPPED_IN_VERSION": ("出賽名單", "WARNING", ()),
    "CAPTURED_BEFORE_PUBLISHED": ("時間", "WARNING", ()),
    "POST_TIME_ADJUSTED": ("賽事身份", "INFO", ()),
    "PERSON_NAME_FORMAT": ("官方欄位", "INFO", ()),
}

SEVERITY_ORDER = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}


@dataclass
class Conflict:
    code: str
    race_ref: str | None
    entity_key: str | None
    field: str | None
    value_a: str | None
    value_b: str | None
    src_a: str | None = None
    src_b: str | None = None
    ref_a: str | None = None
    ref_b: str | None = None
    message: str = ""
    resolved_by: str | None = None
    chosen_source: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def category(self) -> str:
        return CATALOG[self.code][0]

    @property
    def severity(self) -> str:
        return CATALOG[self.code][1]

    @property
    def resolvable_by(self) -> tuple[str, ...]:
        return CATALOG[self.code][2]

    @property
    def conflict_id(self) -> str:
        # 只取值及來源，不取檔案 ID：兩邊值不變則 ID 不變，決議可沿用
        return "C_" + short_hash(
            self.code, self.race_ref, self.entity_key, self.field, self.value_a, self.src_a, self.value_b, self.src_b
        )

    @property
    def blocks_freeze(self) -> bool:
        return self.severity == "CRITICAL" and self.resolved_by is None

    def sort_key(self) -> tuple:
        return (SEVERITY_ORDER[self.severity], self.race_ref or "", self.code, self.entity_key or "", self.field or "", self.conflict_id)

    def as_row(self) -> dict:
        return {
            "conflict_id": self.conflict_id,
            "code": self.code,
            "category": self.category,
            "severity": self.severity,
            "race_ref": self.race_ref,
            "entity_key": self.entity_key,
            "field": self.field,
            "value_a": self.value_a,
            "src_a": self.src_a,
            "ref_a": self.ref_a,
            "value_b": self.value_b,
            "src_b": self.src_b,
            "ref_b": self.ref_b,
            "resolved_by": self.resolved_by,
            "blocks_freeze": self.blocks_freeze,
            "message": self.message,
        }


def ref_of(row: dict | None) -> str | None:
    if row is None:
        return None
    return "｜".join(
        str(x) if x is not None else "-"
        for x in (row.get("source_id"), row.get("source_file_id"), row.get("row_no"), row.get("source_locator"))
    )


def load_decisions(con: duckdb.DuckDBPyConnection) -> tuple[dict[str, dict], list[Conflict]]:
    """同一目標取 reviewed_at 最新者；同一時間有兩個不同決議 → DECISION_CONFLICT，兩個都不採用。"""
    rows = fetch_dicts(con, "SELECT * FROM manual_decisions ORDER BY target_key, reviewed_at_utc, decision_id")
    by_target: dict[str, list[dict]] = {}
    for r in rows:
        by_target.setdefault(r["target_key"], []).append(r)
    effective: dict[str, dict] = {}
    conflicts: list[Conflict] = []
    for target, items in by_target.items():
        latest_ts = max(r["reviewed_at_utc"] for r in items)
        latest = [r for r in items if r["reviewed_at_utc"] == latest_ts]
        contents = {(r["decision_type"], r["internal_id"], r["chosen_source_id"]) for r in latest}
        if len(contents) > 1:
            a, b = latest[0], latest[1]
            conflicts.append(
                Conflict(
                    "DECISION_CONFLICT",
                    None,
                    target,
                    "decision",
                    f"{a['decision_type']}:{a['internal_id'] or a['chosen_source_id']}",
                    f"{b['decision_type']}:{b['internal_id'] or b['chosen_source_id']}",
                    ref_a=f"{a['decision_id']}｜{a['source_file_id']}｜{a['row_no']}",
                    ref_b=f"{b['decision_id']}｜{b['source_file_id']}｜{b['row_no']}",
                    message="同一目標同一時間有兩個不同決議；兩個都不採用",
                    extra={"source_files": {r["source_file_id"] for r in latest}},
                )
            )
            continue
        effective[target] = sorted(latest, key=lambda r: r["decision_id"])[0]
    return effective, conflicts


def apply_conflict_decisions(conflicts: list[Conflict], decisions: dict[str, dict]) -> set[str]:
    applied: set[str] = set()
    for c in conflicts:
        d = decisions.get(c.conflict_id)
        if not d or d["decision_type"] != "CONFLICT_ACCEPT_SOURCE":
            continue
        if "CONFLICT_ACCEPT_SOURCE" not in c.resolvable_by:
            continue
        if d["chosen_source_id"] not in {c.src_a, c.src_b}:
            continue
        c.resolved_by = d["decision_id"]
        c.chosen_source = d["chosen_source_id"]
        applied.add(d["decision_id"])
    return applied
