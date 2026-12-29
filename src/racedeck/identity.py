"""賽事對位、場內配對、身份鍵、外部資料連結，以及按截止時間建構一個賽日的結果。

本模組不讀 race_results（目標場次賽果）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

import duckdb

from racedeck.asof import load_rows, racecard_versions
from racedeck.config import Config
from racedeck.conflicts import Conflict, apply_conflict_decisions, load_decisions, ref_of
from racedeck.db import fetch_dicts
from racedeck.errors import MissingDataError, RaceDeckError
from racedeck.hashing import short_hash
from racedeck.importer import alias_key, make_meeting_key
from racedeck.normalize import effective_suffix, normalize_horse, normalize_person, person_compatible
from racedeck.timeutil import HK_TZ, as_utc, fmt_in_tz, iso_z

TIER_RANK = {"LOCAL_OFFICIAL": 0, "HKJC_OFFICIAL": 1, "MEDIA": 2}


@dataclass
class Target:
    race_ref: str
    race_id: str | None
    runner_key: str
    hkjc: dict | None
    local: dict | None
    pairing: str
    norms: set[str] = field(default_factory=set)
    norm: str = ""
    eff_suffix: str = ""
    birth_cohort: int | None = None
    horse_id: str = ""
    identity_scope: str = ""
    keys: set[str] = field(default_factory=set)
    jockey_norm: str | None = None
    trainer_norm: str | None = None
    jockey_id: str | None = None
    trainer_id: str | None = None
    jockey_norms: set[str] = field(default_factory=set)
    trainer_norms: set[str] = field(default_factory=set)
    status_resolved: str | None = None
    status_source: str | None = None
    saddle_display: str | None = None
    post_time_utc: datetime | None = None


@dataclass
class RaceInfo:
    race_ref: str
    race_id: str | None
    hkjc: dict
    local: dict | None
    identity_status: str
    method: str | None
    post_time_utc: datetime
    min_post_time_utc: datetime
    post_time_source: str
    distance_m: int
    distance_source: str


@dataclass
class BuildResult:
    meeting_key: str
    as_of: datetime | None
    races: list[RaceInfo] = field(default_factory=list)
    targets: list[Target] = field(default_factory=list)
    pp: list[dict] = field(default_factory=list)
    obs: list[dict] = field(default_factory=list)
    stats: list[dict] = field(default_factory=list)
    aliases: dict[str, dict] = field(default_factory=dict)
    conflicts: list[Conflict] = field(default_factory=list)
    exclusions: list[dict] = field(default_factory=list)
    contributing_files: set[str] = field(default_factory=set)
    applied_decisions: set[str] = field(default_factory=set)
    unproven_files: list[dict] = field(default_factory=list)
    unproven_races: list[str] = field(default_factory=list)  # 以 --race 指定，但截止前沒有可證明的 HKJC 版本
    skipped_races: list[str] = field(default_factory=list)  # 同上但沒有指定；只作提示，不屬快照內容

    @property
    def scope_race_ids(self) -> list[str]:
        return sorted({r.race_ref for r in self.races} | set(self.unproven_races))

    @property
    def min_post_time(self) -> datetime | None:
        return min((r.min_post_time_utc for r in self.races), default=None)

    @property
    def blocking(self) -> list[Conflict]:
        return [c for c in self.conflicts if c.blocks_freeze]


def _tiers(cfg: Config) -> dict[str, str]:
    return {s.source_id: s.tier for s in cfg.sources.values()}


def _race_meeting(race: dict) -> str:
    return make_meeting_key(race["host_jurisdiction"], race["venue_code"], race["local_date"])


def horse_id_for(norm: str, eff: str, cohort: int | None, race_ref: str) -> tuple[str, str]:
    if cohort is not None:
        return "H_" + short_hash("horse", norm, eff, cohort), "CROSS_RACE"
    return "H_" + short_hash("horse-race", race_ref, norm, eff), "RACE_ONLY"


def person_id(prefix: str, norm: str | None) -> str | None:
    if not norm:
        return None
    return f"{prefix}_" + short_hash(prefix.lower(), norm)


# ---------------------------------------------------------------- 賽事對位


def _map_races(hk_list, local_by_id, local_list, tol):
    """回傳 [(hk_version, race_id or None, method, conflicts)]。"""
    results = []
    for hv in hk_list:
        hr = hv["race"]
        cs: list[Conflict] = []
        rid, method = None, None
        if hr["race_id"]:
            rid = hr["race_id"]
            if rid in local_by_id:
                method = "LOCAL_RACE_NO"
            else:
                # 訊息不可提及截止後才有的版本：否則後補資料會改變同一快照 ID 的內容
                cs.append(
                    Conflict(
                        "RACE_UNVERIFIED", rid, hr["race_key_src"], "race_id", rid, None,
                        src_a=hr["source_id"], ref_a=ref_of(hr), message="截止前沒有可證明可用的本地官方排位表可核對此場次",
                    )
                )
                method = None
        else:
            cands = [
                lv
                for lv in local_list
                if lv["race"]["distance_m"] == hr["distance_m"]
                and abs(as_utc(lv["race"]["post_time_utc"]) - as_utc(hr["post_time_utc"])) <= timedelta(minutes=tol)
            ]
            if len(cands) == 1:
                rid, method = cands[0]["race"]["race_id"], "TIME_DISTANCE"
            elif not local_list:
                cs.append(
                    Conflict(
                        "RACE_UNVERIFIED", hr["race_key_src"], hr["race_key_src"], "race_id", hr["race_key_src"], None,
                        src_a=hr["source_id"], ref_a=ref_of(hr), message="截止前沒有可證明可用的本地官方排位表可核對此場次",
                    )
                )
            else:
                cs.append(
                    Conflict(
                        "RACE_MAP_AMBIGUOUS", hr["race_key_src"], hr["race_key_src"], "race_id", hr["race_key_src"],
                        ";".join(sorted(c["race"]["race_id"] for c in cands)) or None,
                        src_a=hr["source_id"], ref_a=ref_of(hr),
                        message="找不到唯一途程相同且開跑時間在容差內的本地場次" if not cands else "多於一個本地場次吻合",
                    )
                )
        results.append((hv, rid, method, cs))
    # 多場 HKJC 對同一本地場次
    by_rid: dict[str, list] = {}
    for item in results:
        if item[1]:
            by_rid.setdefault(item[1], []).append(item)
    for rid, items in by_rid.items():
        if len(items) > 1:
            keys = sorted(i[0]["race"]["race_key_src"] for i in items)
            for i in items:
                i[3].append(
                    Conflict(
                        "RACE_MAP_AMBIGUOUS", rid, i[0]["race"]["race_key_src"], "race_id", ";".join(keys), rid,
                        src_a=i[0]["race"]["source_id"], message="多場 HKJC 場次對到同一本地場次",
                    )
                )
    return results


def target_race_post_times(con: duckdb.DuckDBPyConnection, cfg: Config) -> dict[str, datetime]:
    """全部資料下的目標場次（HKJC 已對位）→ 最早開跑時間（naive UTC）。供 target_results 匯入核對。"""
    versions, _ = racecard_versions(con, None, _tiers(cfg))
    hk = [v for v in versions.values() if v["tier"] == "HKJC_OFFICIAL"]
    local = [v for v in versions.values() if v["tier"] == "LOCAL_OFFICIAL"]
    out: dict[str, datetime] = {}
    for hv in hk:
        meeting = _race_meeting(hv["race"])
        lv_list = [lv for lv in local if _race_meeting(lv["race"]) == meeting]
        lby = {lv["race"]["race_id"]: lv for lv in lv_list}
        for v, rid, _, _ in _map_races([hv], lby, lv_list, cfg.tol_minutes):
            if rid:
                times = [v["race"]["post_time_utc"]] + ([lby[rid]["race"]["post_time_utc"]] if rid in lby else [])
                out[rid] = min(times + ([out[rid]] if rid in out else []))
    return out


# ---------------------------------------------------------------- 建構


class MeetingBuilder:
    def __init__(self, con: duckdb.DuckDBPyConnection, cfg: Config, meeting_key: str, as_of: datetime | None, race_filter: list[str] | None = None):
        self.con = con
        self.cfg = cfg
        self.meeting_key = meeting_key
        self.as_of = as_of
        self.race_filter = race_filter
        self.res = BuildResult(meeting_key=meeting_key, as_of=as_of)
        self.decisions: dict[str, dict] = {}
        self.tiers = _tiers(cfg)

    # ---- 主流程

    def build(self) -> BuildResult:
        res = self.res
        self.decisions, dec_conflicts = load_decisions(self.con)
        res.conflicts.extend(dec_conflicts)
        versions, vconf = racecard_versions(self.con, self.as_of, self.tiers)
        hk_list = sorted(
            (v for v in versions.values() if v["tier"] == "HKJC_OFFICIAL" and _race_meeting(v["race"]) == self.meeting_key),
            key=lambda v: (v["race"]["hkjc_simulcast_code"] or "", v["race"]["hkjc_race_no"] or 0, v["race"]["race_key_src"]),
        )
        local_list = sorted(
            (v for v in versions.values() if v["tier"] == "LOCAL_OFFICIAL" and _race_meeting(v["race"]) == self.meeting_key),
            key=lambda v: v["race"]["race_id"],
        )
        if not hk_list:
            return self._unproven_or_missing()
        meeting_keys = {(v["race"]["source_id"], v["race"]["race_key_src"]) for v in hk_list + local_list}
        res.conflicts.extend(c for c in vconf if (c.src_a, c.entity_key) in meeting_keys)
        local_by_id = {v["race"]["race_id"]: v for v in local_list}
        mapped = _map_races(hk_list, local_by_id, local_list, self.cfg.tol_minutes)
        races: list[tuple[dict, dict | None, RaceInfo, list[Conflict]]] = []
        for hv, rid, method, cs in mapped:
            hr = hv["race"]
            race_ref = rid or hr["race_id"] or hr["race_key_src"]
            if self.race_filter and race_ref not in self.race_filter:
                continue
            lv = local_by_id.get(rid) if rid else None
            races.append((hv, lv, self._race_info(race_ref, rid or hr["race_id"], hv, lv, method, cs), cs))
        self._late_races(versions, {info.race_ref for _, _, info, _ in races})
        for hv, lv, info, cs in races:
            res.races.append(info)
            res.conflicts.extend(cs)
            res.contributing_files.add(hv["race"]["source_file_id"])
            if lv:
                res.contributing_files.add(lv["race"]["source_file_id"])
            self._dropped(hv, info.race_ref)
            if lv:
                self._dropped(lv, info.race_ref)
            self._pair(info, hv, lv)
        self._identity_checks()
        self._link_pp()
        self._link_obs()
        self._link_stats()
        res.applied_decisions |= apply_conflict_decisions(res.conflicts, self.decisions)
        self._finalize_status()
        self._decision_files()
        self._evidence_files()
        return res

    def _late_races(self, versions: dict, found: set[str]) -> None:
        """HKJC 版本全部在截止後才可證明的場次：有指定 → 關鍵衝突；沒有指定 → 只作提示。"""
        if self.as_of is None:
            late = {}
        else:
            every, _ = racecard_versions(self.con, None, self.tiers)
            in_meeting = {k: v for k, v in every.items() if _race_meeting(v["race"]) == self.meeting_key}
            local = [v for v in in_meeting.values() if v["tier"] == "LOCAL_OFFICIAL"]
            hk = [v for k, v in in_meeting.items() if v["tier"] == "HKJC_OFFICIAL" and k not in versions]
            mapped = _map_races(hk, {v["race"]["race_id"]: v for v in local}, local, self.cfg.tol_minutes)
            late = {rid or hv["race"]["race_key_src"]: hv["race"] for hv, rid, _, _ in mapped}
        if not self.race_filter:
            self.res.skipped_races = sorted(late)
            return
        unknown = sorted(set(self.race_filter) - found - set(late))
        if unknown:
            raise RaceDeckError(f"--race 指定的場次不在此賽日的 HKJC 名單內：{', '.join(unknown)}")
        for ref in sorted(set(self.race_filter) & set(late)):
            self.res.unproven_races.append(ref)
            self._add_unproven([late[ref]], ref)

    def _unproven_or_missing(self) -> BuildResult:
        res = self.res
        if self.as_of is None:
            raise MissingDataError(f"HKJC 排位表（{self.meeting_key}）", "先匯入 HKJC 官方排位表 CSV 及 PDF")
        all_versions, _ = racecard_versions(self.con, None, self.tiers)
        later = [v for v in all_versions.values() if v["tier"] == "HKJC_OFFICIAL" and _race_meeting(v["race"]) == self.meeting_key]
        if not later:
            raise MissingDataError(f"HKJC 排位表（{self.meeting_key}）", "先匯入 HKJC 官方排位表 CSV 及 PDF")
        self._add_unproven([v["race"] for v in later], self.meeting_key)
        self._decision_files()
        self._evidence_files()
        return res

    def _add_unproven(self, races: list[dict], race_ref: str) -> None:
        """列出這些 HKJC 場次的所有版本（全部都不能證明截止前可用）。"""
        res = self.res
        files = fetch_dicts(
            self.con,
            "SELECT DISTINCT source_file_id, source_id, captured_at_utc, published_at_utc, evidence_grade "
            "FROM races WHERE source_id IN (SELECT unnest(?)) AND race_key_src IN (SELECT unnest(?)) ORDER BY source_file_id",
            [sorted({r["source_id"] for r in races}), sorted({r["race_key_src"] for r in races})],
        )
        for f in files:
            res.unproven_files.append(f)
            res.contributing_files.add(f["source_file_id"])
            res.conflicts.append(
                Conflict(
                    "TARGET_CARD_UNPROVEN",
                    race_ref,
                    f["source_file_id"],
                    "available_at_utc",
                    f"captured={iso_z(f['captured_at_utc'])} published={iso_z(f['published_at_utc']) or '-'} grade={f['evidence_grade'] or 'NONE'}",
                    f"as_of={iso_z(self.as_of)}",
                    src_a=f["source_id"],
                    message="截止前沒有可證明可用的 HKJC 排位表版本；不能列出賽前名單",
                )
            )

    # ---- 賽事

    def _race_info(self, race_ref, race_id, hv, lv, method, cs) -> RaceInfo:
        hr = hv["race"]
        hk_post = as_utc(hr["post_time_utc"])
        if lv is None:
            status = "UNVERIFIED"
            return RaceInfo(race_ref, race_id, hr, None, status, method, hk_post, hk_post, hr["source_id"], hr["distance_m"], hr["source_id"])
        lr = lv["race"]
        lc_post = as_utc(lr["post_time_utc"])
        diff = abs(lc_post - hk_post)
        if lr["distance_m"] != hr["distance_m"]:
            cs.append(
                Conflict(
                    "RACE_FIELD_MISMATCH", race_ref, race_ref, "distance_m", str(hr["distance_m"]), str(lr["distance_m"]),
                    src_a=hr["source_id"], src_b=lr["source_id"], ref_a=ref_of(hr), ref_b=ref_of(lr), message="途程不同",
                )
            )
        if diff > timedelta(minutes=self.cfg.tol_minutes):
            cs.append(
                Conflict(
                    "RACE_FIELD_MISMATCH", race_ref, race_ref, "post_time_utc", iso_z(hk_post), iso_z(lc_post),
                    src_a=hr["source_id"], src_b=lr["source_id"], ref_a=ref_of(hr), ref_b=ref_of(lr),
                    message=f"開跑時間相差 {int(diff.total_seconds() // 60)} 分鐘，超出容差 {self.cfg.tol_minutes} 分鐘",
                )
            )
        elif diff > timedelta(0):
            cs.append(
                Conflict(
                    "POST_TIME_ADJUSTED", race_ref, race_ref, "post_time_utc", iso_z(hk_post), iso_z(lc_post),
                    src_a=hr["source_id"], src_b=lr["source_id"], ref_a=ref_of(hr), ref_b=ref_of(lr),
                    message=f"開跑時間相差 {int(diff.total_seconds() // 60)} 分鐘（容差內）",
                )
            )
        return RaceInfo(
            race_ref, race_id, hr, lr, "VERIFIED", method, lc_post, min(lc_post, hk_post), lr["source_id"],
            lr["distance_m"], lr["source_id"],
        )

    def _dropped(self, version: dict, race_ref: str) -> None:
        prev = version.get("previous")
        if not prev:
            return
        self.res.contributing_files.add(prev["race"]["source_file_id"])
        now_keys = {(r["horse_name_norm"], r["country_suffix"]) for r in version["runners"]}
        for r in prev["runners"]:
            if (r["horse_name_norm"], r["country_suffix"]) not in now_keys:
                self.res.conflicts.append(
                    Conflict(
                        "RUNNER_DROPPED_IN_VERSION", race_ref, f"{race_ref}#{r['saddle_no_raw']}", "runner",
                        r["horse_name_raw"], None, src_a=r["source_id"], src_b=version["race"]["source_id"],
                        ref_a=ref_of(r), message="新版本少了舊版本的馬，且沒有標明狀態",
                    )
                )

    # ---- 場內配對

    def _eff(self, row: dict) -> str:
        return effective_suffix(row["country_suffix"], self.cfg.home_suffix)

    def _pair(self, info: RaceInfo, hv: dict, lv: dict | None) -> None:
        res = self.res
        race_ref = info.race_ref
        hk_rows = hv["runners"]
        lc_rows = lv["runners"] if lv else []
        for side, rows in (("HKJC", hk_rows), ("LOCAL", lc_rows)):
            seen_s: dict[str, dict] = {}
            seen_n: dict[tuple, dict] = {}
            for r in rows:
                s = r["saddle_no_raw"].strip().upper().lstrip("0") or "0"
                k = (r["horse_name_norm"], self._eff(r))
                if s in seen_s:
                    res.conflicts.append(
                        Conflict("RUNNER_DUPLICATE", race_ref, f"{race_ref}#{s}", "saddle_no", seen_s[s]["horse_name_raw"], r["horse_name_raw"],
                                 src_a=r["source_id"], src_b=r["source_id"], ref_a=ref_of(seen_s[s]), ref_b=ref_of(r), message=f"{side} 同場重複馬號")
                    )
                if k in seen_n:
                    res.conflicts.append(
                        Conflict("RUNNER_DUPLICATE", race_ref, f"{race_ref}#{r['horse_name_norm']}", "horse", seen_n[k]["saddle_no_raw"], r["saddle_no_raw"],
                                 src_a=r["source_id"], src_b=r["source_id"], ref_a=ref_of(seen_n[k]), ref_b=ref_of(r), message=f"{side} 同場重複馬匹")
                    )
                seen_s.setdefault(s, r)
                seen_n.setdefault(k, r)
        hk_by = {}
        for r in hk_rows:
            hk_by.setdefault((r["horse_name_norm"], self._eff(r)), r)
        lc_by = {}
        for r in lc_rows:
            lc_by.setdefault((r["horse_name_norm"], self._eff(r)), r)
        pairs: list[tuple[dict | None, dict | None, str]] = []
        for k, h in hk_by.items():
            if k in lc_by:
                pairs.append((h, lc_by[k], "PAIRED"))
        paired_h = {id(p[0]) for p in pairs}
        paired_l = {id(p[1]) for p in pairs}
        un_h = [r for r in hk_by.values() if id(r) not in paired_h]
        un_l = [r for r in lc_by.values() if id(r) not in paired_l]
        # 人工確認：HKJC 馬匹別名 → 本地馬 horse_id
        for h in list(un_h):
            d = self.decisions.get(h["alias_key"])
            if d and d["decision_type"] == "ALIAS_CONFIRM":
                for l in list(un_l):
                    if self._horse_from(l, race_ref)[0] == d["internal_id"]:
                        pairs.append((h, l, "PAIRED"))
                        un_h.remove(h)
                        un_l.remove(l)
                        res.applied_decisions.add(d["decision_id"])
                        break
        # 同馬號、不同馬名
        lc_by_saddle = {}
        for l in un_l:
            lc_by_saddle.setdefault(l["saddle_no_raw"].strip().upper().lstrip("0"), l)
        for h in list(un_h):
            s = h["saddle_no_raw"].strip().upper().lstrip("0")
            l = lc_by_saddle.get(s)
            if l is not None and l in un_l:
                c = Conflict(
                    "HORSE_NAME_MISMATCH", race_ref, f"{race_ref}#{s}", "horse_name", h["horse_name_raw"], l["horse_name_raw"],
                    src_a=h["source_id"], src_b=l["source_id"], ref_a=ref_of(h), ref_b=ref_of(l),
                    message="同場同馬號，兩官方來源馬名不同",
                )
                res.conflicts.append(c)
                pairs.append((h, l, "NAME_MISMATCH"))
                un_h.remove(h)
                un_l.remove(l)
        for h in un_h:
            if lv is not None:
                res.conflicts.append(
                    Conflict(
                        "RUNNER_SET_MISMATCH", race_ref, f"{race_ref}#{h['saddle_no_raw'].strip().upper().lstrip('0')}", "runner", h["horse_name_raw"], None,
                        src_a=h["source_id"], src_b=lv["race"]["source_id"], ref_a=ref_of(h), message="只出現在 HKJC 名單",
                    )
                )
            pairs.append((h, None, "HKJC_ONLY"))
        for l in un_l:
            res.conflicts.append(
                Conflict(
                    "RUNNER_SET_MISMATCH", race_ref, f"{race_ref}#{l['saddle_no_raw'].strip().upper().lstrip('0')}", "runner", None, l["horse_name_raw"],
                    src_a=hv["race"]["source_id"], src_b=l["source_id"], ref_b=ref_of(l), message="只出現在本地官方名單",
                )
            )
            pairs.append((None, l, "LOCAL_ONLY"))
        for h, l, pairing in pairs:
            self._target(info, h, l, pairing)

    def _horse_from(self, row: dict, race_ref: str, other: dict | None = None) -> tuple[str, str, int | None, str, str]:
        eff = self._eff(row)
        cohort = row["birth_cohort"]
        if cohort is None and other is not None:
            cohort = other["birth_cohort"]
        hid, scope = horse_id_for(row["horse_name_norm"], eff, cohort, race_ref)
        return hid, scope, cohort, row["horse_name_norm"], eff

    def _target(self, info: RaceInfo, h: dict | None, l: dict | None, pairing: str) -> None:
        res = self.res
        race_ref = info.race_ref
        basis = l or h
        other = h if l else None
        hid, scope, cohort, norm, eff = self._horse_from(basis, race_ref, other)
        hk_s = h["saddle_no_raw"].strip().upper().lstrip("0") if h else None
        lc_s = l["saddle_no_raw"].strip().upper().lstrip("0") if l else None
        t = Target(
            race_ref=race_ref,
            race_id=info.race_id,
            runner_key=f"{race_ref}#{hk_s or lc_s}",
            hkjc=h,
            local=l,
            pairing=pairing,
            norm=norm,
            eff_suffix=eff,
            birth_cohort=cohort,
            horse_id=hid,
            identity_scope=scope,
            post_time_utc=info.min_post_time_utc,
        )
        t.norms = {r["horse_name_norm"] for r in (h, l) if r}
        t.keys = {f"{race_ref}#{s}" for s in (hk_s, lc_s) if s}
        if info.race_id:
            t.keys |= {f"{info.race_id}#{s}" for s in (hk_s, lc_s) if s}
        t.jockey_norm = (l or {}).get("jockey_norm") or (h or {}).get("jockey_norm")
        t.trainer_norm = (l or {}).get("trainer_norm") or (h or {}).get("trainer_norm")
        t.jockey_norms = {r["jockey_norm"] for r in (h, l) if r and r["jockey_norm"]}
        t.trainer_norms = {r["trainer_norm"] for r in (h, l) if r and r["trainer_norm"]}
        t.jockey_id = person_id("J", t.jockey_norm)
        t.trainer_id = person_id("T", t.trainer_norm)
        t.saddle_display = hk_s or lc_s
        if h and l:
            self._compare_fields(t, h, l)
        else:
            t.status_resolved = (h or l)["status"] if info.local is None or pairing == "LOCAL_ONLY" else None
            t.status_source = (h or l)["source_id"] if t.status_resolved else None
            if pairing == "LOCAL_ONLY":
                t.status_resolved, t.status_source = l["status"], l["source_id"]
        res.targets.append(t)
        for r in (h, l):
            if r:
                if pairing == "NAME_MISMATCH" and r is h:
                    self._alias_status(r["alias_key"], None, "PROPOSED", "RACE_CONTEXT", [hid])
                else:
                    self._alias_status(r["alias_key"], hid, "CONFIRMED_STRUCTURAL", "RACE_CONTEXT")
                for pk, pn in (("JOCKEY", r["jockey_norm"]), ("TRAINER", r["trainer_norm"])):
                    if pn:
                        self._alias_status(alias_key(pk, r["source_id"], "NAME_KEY", pn), person_id(pk[0], pn), "CONFIRMED_STRUCTURAL", "RACE_CONTEXT")
        hr = info.hkjc
        if hr.get("alias_key"):
            self._alias_status(hr["alias_key"], info.race_id, "CONFIRMED_KEY" if info.race_id and info.local else "UNMATCHED", info.method)

    def _compare_fields(self, t: Target, h: dict, l: dict) -> None:
        res = self.res
        rr = t.race_ref
        ek = t.runner_key
        hs = h["saddle_no_raw"].strip().upper().lstrip("0")
        ls = l["saddle_no_raw"].strip().upper().lstrip("0")
        saddle_c = None
        if hs != ls and t.pairing == "PAIRED":
            saddle_c = Conflict("RUNNER_SADDLE_MISMATCH", rr, ek, "saddle_no", h["saddle_no_raw"], l["saddle_no_raw"],
                                src_a=h["source_id"], src_b=l["source_id"], ref_a=ref_of(h), ref_b=ref_of(l), message="同一匹馬兩邊馬號不同")
            res.conflicts.append(saddle_c)
        status_c = None
        if h["status"] != l["status"]:
            status_c = Conflict("RUNNER_STATUS_MISMATCH", rr, ek, "status", h["status"], l["status"],
                                src_a=h["source_id"], src_b=l["source_id"], ref_a=ref_of(h), ref_b=ref_of(l), message="同一匹馬兩邊出賽狀態不同")
            res.conflicts.append(status_c)
            t.status_resolved, t.status_source = None, None
        else:
            t.status_resolved, t.status_source = l["status"], l["source_id"]
        if h["draw"] is not None and l["draw"] is not None and h["draw"] != l["draw"]:
            res.conflicts.append(Conflict("FIELD_VALUE_MISMATCH", rr, ek, "draw", str(h["draw"]), str(l["draw"]),
                                          src_a=h["source_id"], src_b=l["source_id"], ref_a=ref_of(h), ref_b=ref_of(l), message="檔位不同"))
        if h["weight_kg"] is not None and l["weight_kg"] is not None:
            if abs(Decimal(h["weight_kg"]) - Decimal(l["weight_kg"])) > Decimal(str(self.cfg.weight_tol_kg)):
                res.conflicts.append(Conflict("FIELD_VALUE_MISMATCH", rr, ek, "weight", h["weight_raw"], l["weight_raw"],
                                              src_a=h["source_id"], src_b=l["source_id"], ref_a=ref_of(h), ref_b=ref_of(l),
                                              message=f"負磅相差超過 {self.cfg.weight_tol_kg} kg"))
        for fld in ("jockey", "trainer"):
            a, b = h[f"{fld}_norm"], l[f"{fld}_norm"]
            if a and b and a != b:
                code = "PERSON_NAME_FORMAT" if person_compatible(a, b) else "FIELD_VALUE_MISMATCH"
                res.conflicts.append(Conflict(code, rr, ek, fld, h[f"{fld}_raw"], l[f"{fld}_raw"],
                                              src_a=h["source_id"], src_b=l["source_id"], ref_a=ref_of(h), ref_b=ref_of(l),
                                              message="姓名寫法不同（同姓、名字首字母相同）" if code == "PERSON_NAME_FORMAT" else f"{'騎師' if fld == 'jockey' else '練馬師'}不同"))
        if h["age"] is not None and l["age"] is not None and h["age"] != l["age"]:
            res.conflicts.append(Conflict("FIELD_VALUE_MISMATCH", rr, ek, "age", str(h["age"]), str(l["age"]),
                                          src_a=h["source_id"], src_b=l["source_id"], ref_a=ref_of(h), ref_b=ref_of(l), message="馬齡不同"))
        if h["birth_cohort"] is not None and l["birth_cohort"] is not None and h["birth_cohort"] != l["birth_cohort"]:
            res.conflicts.append(Conflict("FIELD_VALUE_MISMATCH", rr, ek, "birth_cohort", str(h["birth_cohort"]), str(l["birth_cohort"]),
                                          src_a=h["source_id"], src_b=l["source_id"], ref_a=ref_of(h), ref_b=ref_of(l), message="出生季不同；以本地官方為準"))

    def _identity_checks(self) -> None:
        res = self.res
        by_hid: dict[str, list[Target]] = {}
        for t in res.targets:
            if t.pairing != "LOCAL_ONLY":
                by_hid.setdefault(t.horse_id, []).append(t)
        for hid, ts in by_hid.items():
            if len(ts) > 1:
                keys = sorted(t.runner_key for t in ts)
                for t in ts:
                    res.conflicts.append(Conflict("HORSE_ID_COLLISION", t.race_ref, t.runner_key, "horse_id", hid, ";".join(keys),
                                                  message="兩匹目標馬解析為同一 horse_id"))
        by_src: dict[tuple, set] = {}
        for t in res.targets:
            for r in (t.hkjc, t.local):
                if r and r["source_horse_id"]:
                    by_src.setdefault((r["source_id"], r["source_horse_id"]), set()).add((t.norm, t.eff_suffix, t.birth_cohort))
        for (sid, shid), keys in by_src.items():
            if len(keys) > 1:
                res.conflicts.append(Conflict("HORSE_ID_COLLISION", None, f"{sid}:{shid}", "source_horse_id", str(sorted(map(str, keys))), None,
                                              src_a=sid, message="同一來源馬匹編號對應不同身份鍵"))

    # ---- 外部資料連結

    def _alias_status(self, key: str | None, internal_id: str | None, status: str, method: str | None, candidates: list[str] | None = None, decision_id: str | None = None) -> None:
        if not key:
            return
        self.res.aliases[key] = {
            "alias_key": key,
            "internal_id": internal_id,
            "match_status": status,
            "match_method": method,
            "candidate_ids": ";".join(sorted(set(candidates))) if candidates else None,
            "decision_id": decision_id,
        }

    def _scope_targets(self) -> list[Target]:
        return [t for t in self.res.targets if t.pairing != "LOCAL_ONLY"]

    def _link_horse(self, row: dict, norm: str, eff: str, cohort: int | None, anchor: str | None) -> tuple[Target | None, str | None, list[Target], str]:
        """回傳 (目標, 方法, 候選, 狀態)。狀態：CONFIRMED_*／PROPOSED／AMBIGUOUS／UNMATCHED／REJECTED／IRRELEVANT。"""
        targets = self._scope_targets()
        d = self.decisions.get(row.get("alias_key") or "")
        if d and d["decision_type"] == "ALIAS_REJECT":
            self.res.applied_decisions.add(d["decision_id"])
            names = [t for t in targets if norm in t.norms]
            return None, "MANUAL", names, "REJECTED" if names or anchor else "IRRELEVANT"
        if anchor:
            hits = [t for t in targets if anchor in t.keys]
            if hits:
                t = hits[0]
                if norm in t.norms and eff == t.eff_suffix:
                    return t, "ANCHOR", [], "CONFIRMED_STRUCTURAL"
                return None, "ANCHOR", [t], "UNMATCHED"
        shid = row.get("source_horse_id")
        if shid:
            for t in targets:
                for r in (t.hkjc, t.local):
                    if r and r["source_id"] == row["source_id"] and r["source_horse_id"] == shid:
                        return t, "SOURCE_ID", [], "CONFIRMED_SOURCE_ID"
        if cohort is not None:
            for t in targets:
                if norm in t.norms and eff == t.eff_suffix and t.birth_cohort == cohort:
                    return t, "FULL_KEY", [], "CONFIRMED_KEY"
        if d and d["decision_type"] == "ALIAS_CONFIRM":
            for t in targets:
                if t.horse_id == d["internal_id"]:
                    self.res.applied_decisions.add(d["decision_id"])
                    return t, "MANUAL", [], "CONFIRMED_MANUAL"
        named = [t for t in targets if norm in t.norms]
        if not named:
            return None, None, [], "IRRELEVANT"
        cands = [
            t for t in named
            if t.eff_suffix == eff and not (cohort is not None and t.birth_cohort is not None and cohort != t.birth_cohort)
        ]
        if not cands:
            return None, None, named, "UNMATCHED"
        if len(cands) == 1:
            return None, None, cands, "PROPOSED"
        return None, None, cands, "AMBIGUOUS"

    def _pending(self, row: dict, table: str, row_id: str, status: str, cands: list[Target], name: str) -> None:
        res = self.res
        res.exclusions.append({"table_name": table, "row_id": row_id, "reason": "UNLINKED_CANDIDATE", "detail": status})
        res.contributing_files.add(row["source_file_id"])
        if status in ("PROPOSED", "AMBIGUOUS", "UNMATCHED"):
            res.conflicts.append(
                Conflict(
                    "ALIAS_PENDING", cands[0].race_ref if cands else None, row.get("alias_key"), "horse", name,
                    ";".join(sorted(t.horse_id for t in cands)) or None, src_a=row["source_id"], ref_a=ref_of(row),
                    message={"PROPOSED": "同名唯一候選，未確認，不連結", "AMBIGUOUS": "多於一個同名候選，不連結",
                             "UNMATCHED": "同名但身份資料不符或錨點馬名不符，不連結"}[status],
                )
            )

    def _link_pp(self) -> None:
        res = self.res
        rows = load_rows(self.con, "past_performances", self.as_of)
        scope_ids = set()
        for r in res.races:
            scope_ids.add(r.race_ref)
            if r.race_id:
                scope_ids.add(r.race_id)
        linked: dict[str, list[dict]] = {}
        for row in sorted(rows, key=lambda r: r["pp_row_id"]):
            eff = effective_suffix(row["country_suffix"], self.cfg.home_suffix)
            t, method, cands, status = self._link_horse(row, row["horse_name_norm"], eff, row["birth_cohort"], row["anchor_runner_key"])
            if status == "IRRELEVANT":
                continue
            if t is None:
                self._alias_status(row["alias_key"], None, status, method, [c.horse_id for c in cands],
                                   (self.decisions.get(row["alias_key"]) or {}).get("decision_id") if status == "REJECTED" else None)
                if status != "REJECTED":
                    self._pending(row, "past_performances", row["pp_row_id"], status, cands, row["horse_name_raw"])
                else:
                    res.exclusions.append({"table_name": "past_performances", "row_id": row["pp_row_id"], "reason": "UNLINKED_CANDIDATE", "detail": "REJECTED"})
                    res.contributing_files.add(row["source_file_id"])
                continue
            self._alias_status(row["alias_key"], t.horse_id, status, method, None,
                               (self.decisions.get(row["alias_key"]) or {}).get("decision_id") if method == "MANUAL" else None)
            if row["run_race_id"] and row["run_race_id"] in scope_ids:
                res.exclusions.append({"table_name": "past_performances", "row_id": row["pp_row_id"], "reason": "TARGET_RACE_PP", "detail": row["run_race_id"]})
                res.contributing_files.add(row["source_file_id"])
                continue
            if as_utc(row["event_at_utc"]) >= t.post_time_utc:
                res.exclusions.append({"table_name": "past_performances", "row_id": row["pp_row_id"], "reason": "EVENT_NOT_BEFORE_POST", "detail": iso_z(row["event_at_utc"])})
                res.contributing_files.add(row["source_file_id"])
                continue
            linked.setdefault(t.runner_key, []).append({**row, "_target": t, "_method": method})
        for rk, items in linked.items():
            groups: dict = {}
            for it in items:
                groups.setdefault(it["run_local_date"], []).append(it)
            primaries = []
            for day, its in groups.items():
                # 官方優先；同一層級取截止前最新的版本（更正後的賽果）
                its.sort(key=lambda r: r["pp_row_id"])
                its.sort(key=lambda r: r["available_at_utc"] or datetime.min, reverse=True)
                its.sort(key=lambda r: TIER_RANK.get(self.tiers.get(r["source_id"], ""), 9))
                prim = its[0]
                prim["_primary"] = True
                primaries.append(prim)
                for o in its[1:]:
                    o["_primary"] = False
                    for fld, a, b in (
                        ("finish_pos_raw", prim["finish_pos_raw"], o["finish_pos_raw"]),
                        ("distance_m", prim["distance_m"], o["distance_m"]),
                        ("run_venue_code", prim["run_venue_code"], o["run_venue_code"]),
                        ("weight_kg", prim["weight_kg"], o["weight_kg"]),
                        ("jockey", normalize_person(prim["jockey_raw"]), normalize_person(o["jockey_raw"])),
                    ):
                        if a is not None and b is not None and a != b and not (fld == "jockey" and person_compatible(a, b)):
                            res.conflicts.append(
                                Conflict("PP_VALUE_MISMATCH", prim["_target"].race_ref, f"{rk}@{day}", fld, str(a), str(b),
                                         src_a=prim["source_id"], src_b=o["source_id"], ref_a=ref_of(prim), ref_b=ref_of(o),
                                         message="同馬同日往績，同一來源前後版本不同；以較新者為主值，舊值保留"
                                         if prim["source_id"] == o["source_id"]
                                         else "同馬同日往績兩來源不同；以官方為主值，另一來源值保留")
                            )
            primaries.sort(key=lambda r: (r["run_local_date"], r["event_at_utc"], r["pp_row_id"]), reverse=True)
            seq = {p["pp_row_id"]: i + 1 for i, p in enumerate(primaries)}
            for it in items:
                it["_seq"] = seq.get(it["pp_row_id"])
                res.pp.append(it)
                res.contributing_files.add(it["source_file_id"])

    def _link_obs(self) -> None:
        res = self.res
        rows = load_rows(self.con, "observations", self.as_of)
        targets = self._scope_targets()
        key_index: dict[str, Target] = {}
        for t in targets:
            for k in t.keys:
                key_index.setdefault(k, t)
        race_refs = {r.race_ref: r for r in res.races}
        race_alt = {r.race_id: r for r in res.races if r.race_id}
        kept = []
        for row in sorted(rows, key=lambda r: r["obs_id"]):
            et = row["entity_type"]
            ent_key, method, t = None, None, None
            if et == "RUNNER":
                t = key_index.get(row["entity_ref"])
                if t is None:
                    continue
                if row["entity_name_raw"]:
                    norm, suffix = normalize_horse(row["entity_name_raw"], row["country_suffix"])
                    if norm not in t.norms:
                        self._pending(row, "observations", row["obs_id"], "UNMATCHED", [t], row["entity_name_raw"])
                        continue
                ent_key, method = t.runner_key, "RUNNER_CONTEXT"
            elif et == "RACE":
                ri = race_refs.get(row["entity_ref"]) or race_alt.get(row["entity_ref"])
                if ri is None:
                    continue
                ent_key, method = ri.race_ref, "RACE_ID"
            elif et == "HORSE":
                norm, eff, cohort_s = row["entity_ref"].split("|")
                cohort = int(cohort_s) if cohort_s not in ("?", "", "None") else None
                t, method, cands, status = self._link_horse(row, norm, eff, cohort, None)
                if status == "IRRELEVANT":
                    continue
                if t is None:
                    self._alias_status(row["alias_key"], None, status, method, [c.horse_id for c in cands])
                    res.contributing_files.add(row["source_file_id"])
                    if status != "REJECTED":
                        self._pending(row, "observations", row["obs_id"], status, cands, row["entity_name_raw"] or norm)
                    continue
                self._alias_status(row["alias_key"], t.horse_id, status, method)
                ent_key = t.runner_key
            else:
                prefix = "J" if et == "JOCKEY" else "T"
                attr = "jockey_norms" if et == "JOCKEY" else "trainer_norms"
                matches = [t for t in targets if row["entity_ref"] in getattr(t, attr)]
                d = self.decisions.get(row["alias_key"] or "")
                if not matches and d and d["decision_type"] == "ALIAS_CONFIRM":
                    matches = [t for t in targets if (t.jockey_id if et == "JOCKEY" else t.trainer_id) == d["internal_id"]]
                    if matches:
                        res.applied_decisions.add(d["decision_id"])
                if not matches:
                    continue
                pid = matches[0].jockey_id if et == "JOCKEY" else matches[0].trainer_id
                self._alias_status(row["alias_key"], pid, "CONFIRMED_KEY", "NAME_EXACT")
                ent_key, method = pid or person_id(prefix, row["entity_ref"]), "NAME_EXACT"
            post = t.post_time_utc if t else (race_refs.get(ent_key).min_post_time_utc if ent_key in race_refs else None)
            if row["event_at_utc"] is not None and post is not None and as_utc(row["event_at_utc"]) >= post:
                res.exclusions.append({"table_name": "observations", "row_id": row["obs_id"], "reason": "EVENT_NOT_BEFORE_POST", "detail": iso_z(row["event_at_utc"])})
                res.contributing_files.add(row["source_file_id"])
                continue
            kept.append({**row, "_entity_key": ent_key, "_method": method})
            res.contributing_files.add(row["source_file_id"])
        groups: dict[tuple, list[dict]] = {}
        for r in kept:
            groups.setdefault((r["_entity_key"], r["field"], r["rating_system"], r["source_id"]), []).append(r)
        for items in groups.values():
            items.sort(key=lambda r: (r["event_at_utc"] or r["available_at_utc"] or datetime.min, r["available_at_utc"] or datetime.min, r["obs_id"]))
            for i, r in enumerate(items):
                r["_latest"] = i == len(items) - 1
        res.obs.extend(kept)

    def _link_stats(self) -> None:
        res = self.res
        rows = load_rows(self.con, "connection_stats", self.as_of)
        targets = self._scope_targets()
        for row in sorted(rows, key=lambda r: r["stat_id"]):
            st = row["subject_type"]
            jm = [t for t in targets if row["jockey_norm"] and row["jockey_norm"] in t.jockey_norms]
            tm = [t for t in targets if row["trainer_norm"] and row["trainer_norm"] in t.trainer_norms]
            for ak, norm, pref in ((row["jockey_alias_key"], row["jockey_norm"], "J"), (row["trainer_alias_key"], row["trainer_norm"], "T")):
                d = self.decisions.get(ak or "")
                if d and d["decision_type"] == "ALIAS_CONFIRM":
                    hits = [t for t in targets if (t.jockey_id if pref == "J" else t.trainer_id) == d["internal_id"]]
                    if hits:
                        res.applied_decisions.add(d["decision_id"])
                        if pref == "J":
                            jm = hits
                        else:
                            tm = hits
            if st == "JOCKEY":
                ok = bool(jm)
            elif st == "TRAINER":
                ok = bool(tm)
            else:
                ok = bool({id(t) for t in jm} & {id(t) for t in tm})
            if not ok:
                near = [
                    t for t in targets
                    if (row["jockey_norm"] and any(person_compatible(row["jockey_norm"], n) for n in t.jockey_norms))
                    or (row["trainer_norm"] and any(person_compatible(row["trainer_norm"], n) for n in t.trainer_norms))
                ]
                if near:
                    res.exclusions.append({"table_name": "connection_stats", "row_id": row["stat_id"], "reason": "UNLINKED_CANDIDATE", "detail": "PROPOSED"})
                    res.contributing_files.add(row["source_file_id"])
                    for ak in (row["jockey_alias_key"], row["trainer_alias_key"]):
                        if ak:
                            self._alias_status(ak, None, "PROPOSED", None)
                    res.conflicts.append(
                        Conflict("ALIAS_PENDING", near[0].race_ref, row["jockey_alias_key"] or row["trainer_alias_key"], "person",
                                 row["jockey_name_raw"] or row["trainer_name_raw"], None, src_a=row["source_id"], ref_a=ref_of(row),
                                 message="騎練姓名只屬相近寫法，未確認，不連結")
                    )
                continue
            jid = jm[0].jockey_id if jm else None
            tid = tm[0].trainer_id if tm else None
            if row["jockey_alias_key"] and jid:
                self._alias_status(row["jockey_alias_key"], jid, "CONFIRMED_KEY", "NAME_EXACT")
            if row["trainer_alias_key"] and tid:
                self._alias_status(row["trainer_alias_key"], tid, "CONFIRMED_KEY", "NAME_EXACT")
            sd = self.cfg.stat_defs.get(row["definition_key"])
            res.stats.append({**row, "_jockey_id": jid, "_trainer_id": tid,
                              "_definition_status": sd.status if sd and sd.status == "CONFIRMED" else "UNCONFIRMED"})
            res.contributing_files.add(row["source_file_id"])

    # ---- 收尾

    def _finalize_status(self) -> None:
        """按決議套用狀態／馬號；未解決的狀態衝突保持 NULL（報告顯示「未知」）。"""
        by_key: dict[str, list[Conflict]] = {}
        for c in self.res.conflicts:
            if c.entity_key:
                by_key.setdefault(c.entity_key, []).append(c)
        for t in self.res.targets:
            for c in by_key.get(t.runner_key, []):
                if c.code == "RUNNER_STATUS_MISMATCH" and c.resolved_by:
                    src_row = t.hkjc if c.chosen_source == (t.hkjc or {}).get("source_id") else t.local
                    t.status_resolved, t.status_source = src_row["status"], src_row["source_id"]
                if c.code == "RUNNER_SADDLE_MISMATCH" and c.resolved_by:
                    src_row = t.hkjc if c.chosen_source == (t.hkjc or {}).get("source_id") else t.local
                    t.saddle_display = src_row["saddle_no_raw"].strip().upper().lstrip("0")
                if c.code in ("RUNNER_SET_MISMATCH",) and c.resolved_by and t.status_resolved is None:
                    row = t.hkjc or t.local
                    t.status_resolved, t.status_source = row["status"], row["source_id"]
                if c.code == "HORSE_NAME_MISMATCH" and c.resolved_by:
                    t.pairing = "PAIRED"
                    if t.hkjc:
                        self._alias_status(t.hkjc["alias_key"], t.horse_id, "CONFIRMED_MANUAL", "MANUAL", None, c.resolved_by)
                    if t.status_resolved is None and t.hkjc and t.local and t.hkjc["status"] == t.local["status"]:
                        t.status_resolved, t.status_source = t.local["status"], t.local["source_id"]
        for ri in self.res.races:
            for c in self.res.conflicts:
                if c.race_ref == ri.race_ref and c.code == "RACE_FIELD_MISMATCH" and c.resolved_by:
                    if c.field == "distance_m":
                        ri.distance_m = int(c.value_a if c.chosen_source == c.src_a else c.value_b)
                        ri.distance_source = c.chosen_source
                    if c.field == "post_time_utc":
                        chosen = c.value_a if c.chosen_source == c.src_a else c.value_b
                        ri.post_time_utc = as_utc(datetime.strptime(chosen, "%Y-%m-%dT%H:%M:%SZ"))
                        ri.post_time_source = c.chosen_source
            if ri.local is not None:
                blocking = [c for c in self.res.conflicts if c.race_ref == ri.race_ref and c.category == "賽事身份" and c.blocks_freeze]
                if blocking:
                    ri.identity_status = "CONFLICT"
            elif any(c.race_ref == ri.race_ref and c.code == "RACE_MAP_AMBIGUOUS" for c in self.res.conflicts):
                ri.identity_status = "CONFLICT"

    def _decision_files(self) -> None:
        if not self.res.applied_decisions:
            return
        rows = fetch_dicts(
            self.con,
            "SELECT DISTINCT source_file_id FROM manual_decisions WHERE decision_id IN (SELECT unnest(?))",
            [sorted(self.res.applied_decisions)],
        )
        self.res.contributing_files |= {r["source_file_id"] for r in rows}

    def _evidence_files(self) -> None:
        """把構成內容的列所引用的 PDF 原件及其擷取紀錄檔也計入輸入；引發衝突的檔案亦然。"""
        for c in self.res.conflicts:
            self.res.contributing_files |= c.extra.get("source_files", set())
        if not self.res.contributing_files:
            return
        locs = []
        for table in ("races", "runners", "past_performances", "observations", "connection_stats"):
            locs += [
                r[0]
                for r in self.con.execute(
                    f"SELECT DISTINCT source_locator FROM {table} WHERE source_file_id IN (SELECT unnest(?)) AND source_locator LIKE 'pdf:%'",
                    [sorted(self.res.contributing_files)],
                ).fetchall()
            ]
        prefixes = sorted({l.split("#")[0][4:] for l in locs if l})
        for p in prefixes:
            pdfs = fetch_dicts(self.con, "SELECT source_file_id, file_sha256 FROM source_files WHERE kind IN ('hkjc_pdf','local_pdf') AND file_sha256 LIKE ?", [p + "%"])
            for pdf in pdfs:
                self.res.contributing_files.add(pdf["source_file_id"])
                acq = fetch_dicts(self.con, "SELECT DISTINCT source_file_id FROM acquisition_log WHERE file_sha256 = ?", [pdf["file_sha256"]])
                self.res.contributing_files |= {a["source_file_id"] for a in acq}


def meetings_in_db(con: duckdb.DuckDBPyConnection, cfg: Config) -> list[str]:
    tiers = _tiers(cfg)
    rows = fetch_dicts(con, "SELECT DISTINCT source_id, host_jurisdiction, venue_code, local_date FROM races")
    return sorted({make_meeting_key(r["host_jurisdiction"], r["venue_code"], r["local_date"]) for r in rows if tiers.get(r["source_id"]) == "HKJC_OFFICIAL"})


def describe_times(dt: datetime | None, venue_tz: str) -> dict:
    return {"utc": iso_z(dt), "hkt": fmt_in_tz(dt, HK_TZ), "local": fmt_in_tz(dt, venue_tz)}
