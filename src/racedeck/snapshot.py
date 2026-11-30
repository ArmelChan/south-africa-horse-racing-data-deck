"""快照：按截止時間建構 → 輸出 Parquet → 規範化雜湊 → 不可變寫入。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import duckdb

from racedeck import SCHEMA_VERSION, __version__
from racedeck.context import AppContext
from racedeck.db import fetch_dicts, insert_rows
from racedeck.downstream import disabled_modules
from racedeck.errors import IntegrityError, RaceDeckError, SnapshotImmutableError
from racedeck.hashing import canonical_json, sha256_file, table_hash
from racedeck.identity import BuildResult, MeetingBuilder
from racedeck.timeutil import HK_TZ, as_utc, fmt_in_tz, iso_z, to_db

V, I, D, T, B = "VARCHAR", "INTEGER", "DATE", "TIMESTAMP", "BOOLEAN"
W = "DECIMAL(6,2)"
N = "DECIMAL(18,4)"

PROV_COLS = [
    ("source_id", V), ("source_file_id", V), ("row_no", I), ("source_locator", V), ("published_at_utc", T),
    ("captured_at_utc", T), ("available_at_utc", T), ("available_at_basis", V), ("evidence_grade", V), ("evidence_ref", V),
]

SNAP_TABLES: dict[str, tuple[list[tuple[str, str]], list[str]]] = {
    "races": (
        [
            ("race_ref", V), ("race_id", V), ("meeting_key", V), ("host_jurisdiction", V), ("venue_code", V), ("venue_name", V),
            ("local_tz", V), ("local_date", D), ("local_race_no", I), ("hk_meeting_date", D), ("hkjc_simulcast_code", V),
            ("hkjc_race_no", I), ("post_time_utc", T), ("post_time_local", V), ("post_time_hkt", V), ("post_time_source", V),
            ("min_post_time_utc", T), ("post_time_hkjc_utc", T), ("post_time_local_official_utc", T), ("distance_m", I),
            ("distance_source", V), ("distance_hkjc", I), ("distance_local", I), ("surface_raw_local", V), ("surface_raw_hkjc", V),
            ("course_raw_local", V), ("course_raw_hkjc", V), ("class_raw_local", V), ("class_raw_hkjc", V),
            ("race_name_local", V), ("race_name_hkjc", V), ("identity_status", V), ("map_method", V),
            ("hkjc_source_file_id", V), ("hkjc_source_locator", V), ("hkjc_available_at_utc", T),
            ("local_source_file_id", V), ("local_source_locator", V), ("local_available_at_utc", T),
        ],
        ["race_ref"],
    ),
    "runners": (
        [
            ("race_ref", V), ("race_id", V), ("runner_key", V), ("pairing", V), ("saddle_hkjc", V), ("saddle_local", V),
            ("saddle_display", V), ("horse_id", V), ("identity_scope", V), ("birth_cohort", I), ("eff_suffix", V),
            ("horse_name_hkjc", V), ("horse_name_local", V), ("horse_name_zh", V), ("horse_name_norm", V),
            ("status_hkjc", V), ("status_local", V), ("status_resolved", V), ("status_source", V),
            ("draw_hkjc", I), ("draw_local", I), ("weight_hkjc_raw", V), ("weight_hkjc_unit", V), ("weight_hkjc_kg", W),
            ("weight_local_raw", V), ("weight_local_unit", V), ("weight_local_kg", W), ("jockey_hkjc", V), ("jockey_local", V),
            ("trainer_hkjc", V), ("trainer_local", V), ("jockey_id", V), ("trainer_id", V), ("age_hkjc", I), ("age_local", I),
            ("sex_raw", V), ("colour_raw", V), ("sire_raw", V), ("dam_raw", V), ("apprentice_claim_raw", V),
            ("hkjc_runner_row_id", V), ("local_runner_row_id", V), ("hkjc_source_locator", V), ("local_source_locator", V),
            ("hkjc_available_at_utc", T), ("local_available_at_utc", T),
        ],
        ["race_ref", "runner_key", "pairing"],
    ),
    "past_performances": (
        [
            ("runner_key", V), ("horse_id", V), ("pp_row_id", V), ("link_method", V), ("pp_seq", I), ("is_primary", B),
            ("source_tier", V), ("horse_name_raw", V), ("run_local_date", D), ("run_venue_code", V), ("run_venue_raw", V),
            ("run_race_no", I), ("run_race_id", V), ("event_at_utc", T), ("event_time_known", B), ("distance_m", I),
            ("surface_raw", V), ("course_raw", V), ("going_raw", V), ("class_raw", V), ("finish_pos_raw", V), ("finish_pos", I),
            ("field_size", I), ("margin_raw", V), ("weight_raw", V), ("weight_unit", V), ("weight_kg", W), ("draw", I),
            ("jockey_raw", V), ("trainer_raw", V), ("official_rating_at_run_raw", V), ("race_time_raw", V), ("sp_raw", V),
            ("comment_raw", V),
        ]
        + PROV_COLS,
        ["runner_key", "pp_row_id"],
    ),
    "observations": (
        [
            ("entity_key", V), ("entity_type", V), ("obs_id", V), ("link_method", V), ("field", V), ("field_class", V),
            ("value_raw", V), ("value_num", N), ("value_unit", V), ("rating_system", V), ("event_at_utc", T),
            ("is_latest", B), ("source_tier", V), ("entity_name_raw", V),
        ]
        + PROV_COLS,
        ["entity_key", "obs_id"],
    ),
    "connection_stats": (
        [
            ("stat_id", V), ("subject_type", V), ("jockey_id", V), ("trainer_id", V), ("jockey_name_raw", V),
            ("trainer_name_raw", V), ("definition_key", V), ("definition_status", V), ("period_label_raw", V),
            ("period_start", D), ("period_end", D), ("scope_raw", V), ("starts", I), ("wins", I), ("places", I),
            ("win_pct_raw", V), ("event_at_utc", T),
        ]
        + PROV_COLS,
        ["stat_id"],
    ),
    "aliases": (
        [
            ("alias_key", V), ("entity_type", V), ("source_id", V), ("ref_kind", V), ("ref_value", V), ("raw_name", V),
            ("internal_id", V), ("match_status", V), ("match_method", V), ("candidate_ids", V), ("decision_id", V),
        ],
        ["alias_key"],
    ),
    "conflicts": (
        [
            ("conflict_id", V), ("code", V), ("category", V), ("severity", V), ("race_ref", V), ("entity_key", V), ("field", V),
            ("value_a", V), ("src_a", V), ("ref_a", V), ("value_b", V), ("src_b", V), ("ref_b", V), ("resolved_by", V),
            ("blocks_freeze", B), ("message", V),
        ],
        ["conflict_id"],
    ),
    "exclusions": (
        [("table_name", V), ("row_id", V), ("reason", V), ("detail", V)],
        ["table_name", "row_id", "reason"],
    ),
    "evidence": (
        [
            ("file_sha256", V), ("acq_id", V), ("file_name", V), ("method", V), ("url", V), ("fetched_at_utc", T),
            ("http_status", I), ("last_modified_raw", V), ("etag", V), ("wayback_timestamp_utc", T), ("wayback_digest", V),
            ("printed_issue_time_utc", T), ("printed_issue_locator", V), ("user_record_time_utc", T), ("user_record_ref", V),
            ("published_at_utc", T), ("evidence_grade", V), ("evidence_ref", V), ("pdf_source_file_id", V),
            ("pdf_original_name", V), ("pdf_page_count", I), ("acq_source_file_id", V),
        ],
        ["file_sha256", "acq_id"],
    ),
}
TABLE_ORDER = list(SNAP_TABLES)


@dataclass
class SnapshotOutcome:
    status: str  # FROZEN | BLOCKED
    write: str  # CREATED | IDENTICAL_NOOP
    snapshot_id: str
    path: Path
    content_hash: str
    res: BuildResult
    manifest: dict


# ---------------------------------------------------------------- 轉成表


def _prov(row: dict) -> dict:
    return {c: row.get(c) for c, _ in PROV_COLS}


def to_tables(ctx: AppContext, res: BuildResult) -> dict[str, list[dict]]:
    cfg = ctx.cfg
    tiers = {s.source_id: s.tier for s in cfg.sources.values()}
    races = []
    for ri in res.races:
        hr, lr = ri.hkjc, ri.local
        venue = cfg.venues[hr["venue_code"]]
        races.append(
            {
                "race_ref": ri.race_ref, "race_id": ri.race_id, "meeting_key": res.meeting_key,
                "host_jurisdiction": hr["host_jurisdiction"], "venue_code": hr["venue_code"], "venue_name": venue.display_name,
                "local_tz": venue.tz, "local_date": (lr or hr)["local_date"], "local_race_no": (lr or {}).get("local_race_no") or hr.get("local_race_no"),
                "hk_meeting_date": hr["hk_meeting_date"], "hkjc_simulcast_code": hr["hkjc_simulcast_code"], "hkjc_race_no": hr["hkjc_race_no"],
                "post_time_utc": to_db(ri.post_time_utc), "post_time_local": fmt_in_tz(ri.post_time_utc, venue.tz),
                "post_time_hkt": fmt_in_tz(ri.post_time_utc, HK_TZ), "post_time_source": ri.post_time_source,
                "min_post_time_utc": to_db(ri.min_post_time_utc), "post_time_hkjc_utc": hr["post_time_utc"],
                "post_time_local_official_utc": (lr or {}).get("post_time_utc"), "distance_m": ri.distance_m,
                "distance_source": ri.distance_source, "distance_hkjc": hr["distance_m"], "distance_local": (lr or {}).get("distance_m"),
                "surface_raw_local": (lr or {}).get("surface_raw"), "surface_raw_hkjc": hr.get("surface_raw"),
                "course_raw_local": (lr or {}).get("course_raw"), "course_raw_hkjc": hr.get("course_raw"),
                "class_raw_local": (lr or {}).get("class_raw"), "class_raw_hkjc": hr.get("class_raw"),
                "race_name_local": (lr or {}).get("race_name_raw"), "race_name_hkjc": hr.get("race_name_raw"),
                "identity_status": ri.identity_status, "map_method": ri.method,
                "hkjc_source_file_id": hr["source_file_id"], "hkjc_source_locator": hr["source_locator"],
                "hkjc_available_at_utc": hr["available_at_utc"],
                "local_source_file_id": (lr or {}).get("source_file_id"), "local_source_locator": (lr or {}).get("source_locator"),
                "local_available_at_utc": (lr or {}).get("available_at_utc"),
            }
        )
    runners = []
    for t in res.targets:
        h, l = t.hkjc or {}, t.local or {}
        base = l or h
        runners.append(
            {
                "race_ref": t.race_ref, "race_id": t.race_id, "runner_key": t.runner_key, "pairing": t.pairing,
                "saddle_hkjc": h.get("saddle_no_raw"), "saddle_local": l.get("saddle_no_raw"), "saddle_display": t.saddle_display,
                "horse_id": t.horse_id, "identity_scope": t.identity_scope, "birth_cohort": t.birth_cohort, "eff_suffix": t.eff_suffix,
                "horse_name_hkjc": h.get("horse_name_raw"), "horse_name_local": l.get("horse_name_raw"),
                "horse_name_zh": h.get("horse_name_zh_raw"), "horse_name_norm": t.norm,
                "status_hkjc": h.get("status"), "status_local": l.get("status"), "status_resolved": t.status_resolved,
                "status_source": t.status_source, "draw_hkjc": h.get("draw"), "draw_local": l.get("draw"),
                "weight_hkjc_raw": h.get("weight_raw"), "weight_hkjc_unit": h.get("weight_unit"), "weight_hkjc_kg": h.get("weight_kg"),
                "weight_local_raw": l.get("weight_raw"), "weight_local_unit": l.get("weight_unit"), "weight_local_kg": l.get("weight_kg"),
                "jockey_hkjc": h.get("jockey_raw"), "jockey_local": l.get("jockey_raw"),
                "trainer_hkjc": h.get("trainer_raw"), "trainer_local": l.get("trainer_raw"),
                "jockey_id": t.jockey_id, "trainer_id": t.trainer_id, "age_hkjc": h.get("age"), "age_local": l.get("age"),
                "sex_raw": base.get("sex_raw"), "colour_raw": l.get("colour_raw"), "sire_raw": l.get("sire_raw") or h.get("sire_raw"),
                "dam_raw": l.get("dam_raw") or h.get("dam_raw"), "apprentice_claim_raw": l.get("apprentice_claim_raw"),
                "hkjc_runner_row_id": h.get("runner_row_id"), "local_runner_row_id": l.get("runner_row_id"),
                "hkjc_source_locator": h.get("source_locator"), "local_source_locator": l.get("source_locator"),
                "hkjc_available_at_utc": h.get("available_at_utc"), "local_available_at_utc": l.get("available_at_utc"),
            }
        )
    pp = []
    for r in res.pp:
        t = r["_target"]
        pp.append(
            {
                "runner_key": t.runner_key, "horse_id": t.horse_id, "pp_row_id": r["pp_row_id"], "link_method": r["_method"],
                "pp_seq": r.get("_seq"), "is_primary": r["_primary"], "source_tier": tiers.get(r["source_id"]),
                **{k: r[k] for k in (
                    "horse_name_raw", "run_local_date", "run_venue_code", "run_venue_raw", "run_race_no", "run_race_id",
                    "event_at_utc", "event_time_known", "distance_m", "surface_raw", "course_raw", "going_raw", "class_raw",
                    "finish_pos_raw", "finish_pos", "field_size", "margin_raw", "weight_raw", "weight_unit", "weight_kg", "draw",
                    "jockey_raw", "trainer_raw", "official_rating_at_run_raw", "race_time_raw", "sp_raw", "comment_raw",
                )},
                **_prov(r),
            }
        )
    obs = []
    for r in res.obs:
        obs.append(
            {
                "entity_key": r["_entity_key"], "entity_type": r["entity_type"], "obs_id": r["obs_id"], "link_method": r["_method"],
                "field": r["field"], "field_class": r["field_class"], "value_raw": r["value_raw"], "value_num": r["value_num"],
                "value_unit": r["value_unit"], "rating_system": r["rating_system"], "event_at_utc": r["event_at_utc"],
                "is_latest": r["_latest"], "source_tier": tiers.get(r["source_id"]), "entity_name_raw": r["entity_name_raw"],
                **_prov(r),
            }
        )
    stats = []
    for r in res.stats:
        stats.append(
            {
                "stat_id": r["stat_id"], "subject_type": r["subject_type"], "jockey_id": r["_jockey_id"], "trainer_id": r["_trainer_id"],
                "jockey_name_raw": r["jockey_name_raw"], "trainer_name_raw": r["trainer_name_raw"], "definition_key": r["definition_key"],
                "definition_status": r["_definition_status"], "period_label_raw": r["period_label_raw"], "period_start": r["period_start"],
                "period_end": r["period_end"], "scope_raw": r["scope_raw"], "starts": r["starts"], "wins": r["wins"],
                "places": r["places"], "win_pct_raw": r["win_pct_raw"], "event_at_utc": r["event_at_utc"], **_prov(r),
            }
        )
    alias_meta = {}
    if res.aliases:
        for a in fetch_dicts(
            ctx.con, "SELECT * FROM entity_aliases WHERE alias_key IN (SELECT unnest(?))", [sorted(res.aliases)]
        ):
            alias_meta[a["alias_key"]] = a
    aliases = []
    for k, a in res.aliases.items():
        m = alias_meta.get(k, {})
        aliases.append(
            {
                "alias_key": k, "entity_type": m.get("entity_type"), "source_id": m.get("source_id"), "ref_kind": m.get("ref_kind"),
                "ref_value": m.get("ref_value"), "raw_name": m.get("raw_name"), "internal_id": a["internal_id"],
                "match_status": a["match_status"], "match_method": a["match_method"], "candidate_ids": a["candidate_ids"],
                "decision_id": a["decision_id"],
            }
        )
    conflicts = []
    seen = set()
    for c in sorted(res.conflicts, key=lambda c: c.sort_key()):
        if c.conflict_id in seen:
            continue
        seen.add(c.conflict_id)
        conflicts.append({k: v for k, v in c.as_row().items()})
    exclusions = []
    seen_x = set()
    for x in res.exclusions:
        k = (x["table_name"], x["row_id"], x["reason"])
        if k in seen_x:
            continue
        seen_x.add(k)
        exclusions.append(x)
    evidence = []
    if res.contributing_files:
        pdfs = fetch_dicts(
            ctx.con,
            "SELECT source_file_id, file_sha256, original_name, pdf_page_count FROM source_files "
            "WHERE kind IN ('hkjc_pdf','local_pdf') AND source_file_id IN (SELECT unnest(?))",
            [sorted(res.contributing_files)],
        )
        for pdf in pdfs:
            acqs = fetch_dicts(
                ctx.con,
                "SELECT * FROM acquisition_log WHERE file_sha256 = ? AND source_file_id IN (SELECT unnest(?)) ORDER BY acq_id",
                [pdf["file_sha256"], sorted(res.contributing_files)],
            )
            if not acqs:
                evidence.append(
                    {"file_sha256": pdf["file_sha256"], "acq_id": "NONE", "evidence_grade": "NONE",
                     "pdf_source_file_id": pdf["source_file_id"], "pdf_original_name": pdf["original_name"],
                     "pdf_page_count": pdf["pdf_page_count"], "evidence_ref": "沒有擷取紀錄"}
                )
            for a in acqs:
                evidence.append(
                    {
                        **{c: a.get(c) for c, _ in SNAP_TABLES["evidence"][0] if c in a},
                        "pdf_source_file_id": pdf["source_file_id"], "pdf_original_name": pdf["original_name"],
                        "pdf_page_count": pdf["pdf_page_count"], "acq_source_file_id": a["source_file_id"],
                    }
                )
    return {
        "races": races, "runners": runners, "past_performances": pp, "observations": obs,
        "connection_stats": stats, "aliases": aliases, "conflicts": conflicts, "exclusions": exclusions,
        "evidence": evidence,
    }


# ---------------------------------------------------------------- Parquet 及雜湊


def _write_parquet(tables: dict[str, list[dict]], out_dir: Path) -> None:
    con = duckdb.connect()
    try:
        con.execute("SET threads TO 1")
        for name in TABLE_ORDER:
            cols, keys = SNAP_TABLES[name]
            con.execute(f"CREATE TABLE t_{name} ({', '.join(f'{c} {ty}' for c, ty in cols)})")
            rows = tables.get(name, [])
            if rows:
                con.executemany(
                    f"INSERT INTO t_{name} VALUES ({', '.join('?' for _ in cols)})",
                    [[_val(r.get(c)) for c, _ in cols] for r in rows],
                )
            target = (out_dir / f"{name}.parquet").as_posix()
            order = ", ".join(f"{k} NULLS FIRST" for k in keys)
            con.execute(f"COPY (SELECT * FROM t_{name} ORDER BY {order}) TO '{target}' (FORMAT parquet, COMPRESSION zstd)")
    finally:
        con.close()


def _val(v):
    if isinstance(v, datetime):
        return to_db(v)
    return v


def read_table(path: Path) -> tuple[list[str], list[tuple]]:
    con = duckdb.connect()
    try:
        cur = con.execute(f"SELECT * FROM read_parquet('{path.as_posix()}')")
        cols = [d[0] for d in cur.description]
        return cols, cur.fetchall()
    finally:
        con.close()


def read_dicts(path: Path) -> list[dict]:
    cols, rows = read_table(path)
    return [dict(zip(cols, r)) for r in rows]


def compute_hashes(snap_dir: Path) -> tuple[dict[str, str], dict[str, str], str, dict[str, int]]:
    table_hashes, file_hashes, counts = {}, {}, {}
    for name in TABLE_ORDER:
        p = snap_dir / f"{name}.parquet"
        cols, rows = read_table(p)
        table_hashes[name] = table_hash(cols, rows)
        file_hashes[f"{name}.parquet"] = sha256_file(p)
        counts[name] = len(rows)
    content = hashlib.sha256(canonical_json([[n, table_hashes[n]] for n in TABLE_ORDER]).encode("utf-8")).hexdigest()
    return table_hashes, file_hashes, content, counts


def _write_json(path: Path, obj: dict) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, default=str))
        fh.write("\n")


def _make_readonly(d: Path) -> None:
    for p in d.iterdir():
        if p.is_file():
            os.chmod(p, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)


# ---------------------------------------------------------------- 主流程


def input_fingerprints(ctx: AppContext, files: set[str]) -> list[dict]:
    if not files:
        return []
    return fetch_dicts(
        ctx.con,
        "SELECT source_file_id, content_fingerprint, file_sha256, kind, source_id, original_name, is_synthetic "
        "FROM source_files WHERE source_file_id IN (SELECT unnest(?)) ORDER BY source_file_id",
        [sorted(files)],
    )


def make_snapshot_id(meeting_key: str, as_of: datetime, input_hash: str, code_fp: str, params_hash: str, race_refs: list[str]) -> str:
    h = hashlib.sha256(
        canonical_json(
            {"input_hash": input_hash, "code": code_fp, "params": params_hash, "races": race_refs, "as_of": iso_z(as_of), "meeting": meeting_key}
        ).encode("utf-8")
    ).hexdigest()[:8]
    return f"{meeting_key}__asof{as_utc(as_of):%Y%m%dT%H%MZ}__{h}"


def find_snapshot_dir(ctx: AppContext, snapshot_id: str) -> Path:
    for base in (ctx.paths.snapshots, ctx.paths.diagnostics):
        d = base / snapshot_id
        if (d / "manifest.json").exists():
            return d
    raise RaceDeckError(f"[MISSING DATA: 快照 {snapshot_id}] → 找不到 data/snapshots/ 或 out/diagnostics/ 下的同名目錄")


def build_snapshot(ctx: AppContext, meeting_key: str, as_of: datetime, races: list[str] | None = None) -> SnapshotOutcome:
    res = MeetingBuilder(ctx.con, ctx.cfg, meeting_key, as_of, races).build()
    if res.races and as_of >= res.min_post_time:
        raise RaceDeckError(
            f"as_of {iso_z(as_of)} 不早於範圍內最早開跑時間 {iso_z(res.min_post_time)}；停止，不建快照（不改截止時間）"
        )
    inputs = input_fingerprints(ctx, res.contributing_files)
    synth = {bool(i["is_synthetic"]) for i in inputs}
    if len(synth) > 1:
        raise RaceDeckError("快照輸入同時有 SYNTHETIC 及真實來源；不可混合")
    is_synth = synth == {True}
    input_hash = hashlib.sha256(canonical_json(sorted(i["content_fingerprint"] for i in inputs)).encode("utf-8")).hexdigest()
    status = "BLOCKED" if res.blocking else "FROZEN"
    sid = make_snapshot_id(meeting_key, as_of, input_hash, ctx.code["fingerprint"], ctx.cfg.params_hash, res.scope_race_ids)
    base = ctx.paths.snapshots if status == "FROZEN" else ctx.paths.diagnostics
    tables = to_tables(ctx, res)
    manifest_base = {
        "manifest_version": 1,
        "snapshot_id": sid,
        "status": status,
        "meeting_key": meeting_key,
        "race_refs": res.scope_race_ids,
        "as_of": {"utc": iso_z(as_of), "hkt": fmt_in_tz(as_of, HK_TZ), "local": _local_times(ctx, res, as_of)},
        "min_post_time_utc": iso_z(res.min_post_time),
        "inputs": [
            {k: (bool(v) if k == "is_synthetic" else v) for k, v in i.items()} for i in inputs
        ],
        "input_hash": input_hash,
        "code": {"version": __version__, **ctx.code},
        "params_hash": ctx.cfg.params_hash,
        "schema_version": SCHEMA_VERSION,
        "freeze_gate": {
            "status": status,
            "blocking": sorted({c.code for c in res.blocking}),
            "n_blocking": len(res.blocking),
        },
        "synthetic": is_synth,
        "max_pp": ctx.cfg.max_pp,
        "disabled_modules": disabled_modules(),
        "rules": {
            "cutoff": "available_at_utc <= as_of（UTC）；available_at 為 NULL 一律排除",
            "available_at": "有證據（E1–E4）的 published_at，否則 captured_at",
            "target_results": "快照程式不讀 race_results",
            "past_performances": "event_at 必須早於該場開跑，且不屬本次目標場次",
        },
    }
    outcome = materialize(ctx, base, sid, tables, manifest_base)
    content_hash, manifest, write = outcome
    _record(ctx, res, sid, status, as_of, input_hash, content_hash, base / sid, tables, is_synth)
    return SnapshotOutcome(status, write, sid, base / sid, content_hash, res, manifest)


def _local_times(ctx: AppContext, res: BuildResult, as_of: datetime) -> str | None:
    if not res.races:
        return None
    tz = ctx.cfg.venues[res.races[0].hkjc["venue_code"]].tz
    return fmt_in_tz(as_of, tz)


def materialize(ctx: AppContext, base: Path, sid: str, tables: dict[str, list[dict]], manifest_base: dict) -> tuple[str, dict, str]:
    base.mkdir(parents=True, exist_ok=True)
    final = base / sid
    tmp = base / f".{sid}.tmp-{os.getpid()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    try:
        _write_parquet(tables, tmp)
        table_hashes, file_hashes, content_hash, counts = compute_hashes(tmp)
        manifest = {**manifest_base, "table_hashes": table_hashes, "files": file_hashes, "row_counts": counts, "content_hash": content_hash}
        manifest["conflict_summary"] = _conflict_summary(tables["conflicts"])
        _write_json(tmp / "manifest.json", manifest)
        if final.exists():
            existing = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
            if existing.get("content_hash") == content_hash:
                return content_hash, existing, "IDENTICAL_NOOP"
            raise SnapshotImmutableError(
                f"快照 {sid} 已存在而內容不同（{existing.get('content_hash', '')[:12]} ≠ {content_hash[:12]}）；拒絕改寫"
            )
        os.replace(tmp, final)
        _make_readonly(final)
        return content_hash, manifest, "CREATED"
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)


def _conflict_summary(conflicts: list[dict]) -> dict:
    out = {"CRITICAL": 0, "WARNING": 0, "INFO": 0, "blocking": 0}
    for c in conflicts:
        out[c["severity"]] += 1
        out["blocking"] += 1 if c["blocks_freeze"] else 0
    return out


def _record(ctx, res, sid, status, as_of, input_hash, content_hash, path, tables, is_synth) -> None:
    con = ctx.con
    con.execute("BEGIN TRANSACTION")
    try:
        exists = con.execute("SELECT count(*) FROM snapshots WHERE snapshot_id = ?", [sid]).fetchone()[0]
        if not exists:
            insert_rows(
                con,
                "snapshots",
                [
                    {
                        "snapshot_id": sid, "meeting_key": res.meeting_key, "race_ids": ";".join(res.scope_race_ids),
                        "as_of_utc": to_db(as_of), "min_post_time_utc": to_db(res.min_post_time), "status": status,
                        "input_hash": input_hash, "code_version": __version__, "code_fingerprint": ctx.code["fingerprint"],
                        "params_hash": ctx.cfg.params_hash, "schema_version": SCHEMA_VERSION, "content_hash": content_hash,
                        "path": ctx.paths.rel(path), "n_runners": len(tables["runners"]), "n_pp": len(tables["past_performances"]),
                        "n_obs": len(tables["observations"]), "n_stats": len(tables["connection_stats"]),
                        "n_critical": sum(1 for c in tables["conflicts"] if c["severity"] == "CRITICAL"),
                        "n_warning": sum(1 for c in tables["conflicts"] if c["severity"] == "WARNING"),
                        "is_synthetic": is_synth, "run_id": ctx.run_id,
                    }
                ],
            )
        record_findings(ctx, res, as_of)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def record_findings(ctx: AppContext, res: BuildResult, as_of: datetime | None) -> None:
    seen = set()
    rows = []
    for c in sorted(res.conflicts, key=lambda c: c.sort_key()):
        if c.conflict_id in seen:
            continue
        seen.add(c.conflict_id)
        rows.append(
            {
                "run_id": ctx.run_id, "as_of_utc": to_db(as_of), "conflict_id": c.conflict_id, "code": c.code,
                "category": c.category, "severity": c.severity, "race_id": c.race_ref, "entity_key": c.entity_key,
                "field": c.field, "value_a": c.value_a, "value_b": c.value_b, "ref_a": c.ref_a, "ref_b": c.ref_b,
                "resolved_by": c.resolved_by, "blocks_freeze": c.blocks_freeze, "message": c.message,
            }
        )
    existing_c = {r[0] for r in ctx.con.execute("SELECT conflict_id FROM conflicts WHERE run_id = ?", [ctx.run_id]).fetchall()}
    insert_rows(ctx.con, "conflicts", [r for r in rows if r["conflict_id"] not in existing_c])
    existing_a = {r[0] for r in ctx.con.execute("SELECT alias_key FROM alias_resolutions WHERE run_id = ?", [ctx.run_id]).fetchall()}
    insert_rows(
        ctx.con,
        "alias_resolutions",
        [
            {
                "run_id": ctx.run_id, "as_of_utc": to_db(as_of), "alias_key": k, "internal_id": a["internal_id"],
                "match_status": a["match_status"], "match_method": a["match_method"], "candidate_ids": a["candidate_ids"],
                "decision_id": a["decision_id"],
            }
            for k, a in sorted(res.aliases.items())
            if k not in existing_a
        ],
    )


def verify_snapshot(ctx: AppContext, snapshot_id: str) -> dict:
    d = find_snapshot_dir(ctx, snapshot_id)
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    problems = []
    file_hashes = {}
    for name, h in manifest["files"].items():
        p = d / name
        file_hashes[name] = sha256_file(p) if p.exists() else None
        if file_hashes[name] != h:
            problems.append(f"{name} SHA-256 不符" if p.exists() else f"{name} 不見了")
    content_hash = manifest["content_hash"]
    if not problems:
        try:
            _, file_hashes, content_hash, _ = compute_hashes(d)
        except duckdb.Error as exc:
            problems.append(f"Parquet 無法讀取：{exc}")
        if content_hash != manifest["content_hash"]:
            problems.append("content_hash 不符")
    extra = sorted(p.name for p in d.iterdir() if p.name not in set(manifest["files"]) | {"manifest.json"})
    if extra:
        problems.append(f"多出檔案：{', '.join(extra)}")
    db_row = fetch_dicts(ctx.con, "SELECT content_hash, status FROM snapshots WHERE snapshot_id = ?", [snapshot_id])
    if db_row and db_row[0]["content_hash"] != manifest["content_hash"]:
        problems.append("資料庫記錄的 content_hash 與 manifest 不符")
    if problems:
        raise IntegrityError(f"integrity=FAIL snapshot={snapshot_id}：" + "；".join(problems))
    return {"snapshot_id": snapshot_id, "path": d, "content_hash": content_hash, "files": len(file_hashes), "status": manifest["status"]}
