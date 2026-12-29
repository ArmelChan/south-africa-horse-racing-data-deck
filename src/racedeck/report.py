"""研究包：runners.csv（UTF-8 BOM）、research.md、quality.md、manifest.json。

只讀快照目錄內的 Parquet 及 manifest，不讀資料庫；輸出可重現（不含牆鐘時間、不含絕對路徑）。
"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import stat
from datetime import date
from pathlib import Path

from racedeck.context import AppContext
from racedeck.errors import IntegrityError, SnapshotImmutableError
from racedeck.hashing import sha256_bytes
from racedeck.snapshot import TABLE_ORDER, find_snapshot_dir, read_dicts, verify_snapshot
from racedeck.timeutil import HK_TZ, fmt_in_tz, iso_z

UNKNOWN = "未知"
FORBIDDEN_COLUMN_WORDS = ("result", "finish", "placing", "dividend", "payout", "winner", "rank", "score", "composite")

BASE_COLUMNS = [
    "race_id", "local_race_no", "hkjc_simulcast_code", "hkjc_race_no", "venue", "local_date", "post_time_sast",
    "post_time_hkt", "distance_m", "surface_raw", "class_raw", "saddle_no", "saddle_no_local", "horse_name_hkjc",
    "horse_name_local", "horse_name_zh", "horse_id", "identity_scope", "status_resolved", "status_hkjc", "status_local",
    "draw_local", "draw_hkjc", "weight_local", "weight_hkjc", "jockey_local", "jockey_hkjc", "trainer_local", "trainer_hkjc",
]
TAIL_COLUMNS = ["pp_available_n", "pp_shown_n", "last5_positions", "last_run_local_date", "days_since_last_run", "open_conflicts"]


def _u(v) -> str:
    if v is None or v == "":
        return UNKNOWN
    if isinstance(v, bool):
        return "是" if v else "否"
    return str(v)


def _md(v) -> str:
    return _u(v).replace("|", "／").replace("\n", " ")


def _num(s):
    try:
        return (0, int(str(s)))
    except (TypeError, ValueError):
        return (1, str(s))


class Pack:
    def __init__(self, snap_dir: Path):
        self.dir = snap_dir
        self.manifest = json.loads((snap_dir / "manifest.json").read_text(encoding="utf-8"))
        self.t = {name: read_dicts(snap_dir / f"{name}.parquet") for name in TABLE_ORDER}
        self.races = sorted(self.t["races"], key=lambda r: (r["hkjc_simulcast_code"] or "", r["hkjc_race_no"] or 0, r["race_ref"]))
        self.race_by = {r["race_ref"]: r for r in self.races}
        self.runners = [r for r in self.t["runners"] if r["pairing"] != "LOCAL_ONLY"]
        self.local_only = [r for r in self.t["runners"] if r["pairing"] == "LOCAL_ONLY"]
        self.pp_by: dict[str, list[dict]] = {}
        for p in self.t["past_performances"]:
            self.pp_by.setdefault(p["runner_key"], []).append(p)
        self.obs_by: dict[str, list[dict]] = {}
        for o in self.t["observations"]:
            self.obs_by.setdefault(o["entity_key"], []).append(o)
        self.conflicts = self.t["conflicts"]
        self.status = self.manifest["status"]
        self.synthetic = bool(self.manifest.get("synthetic"))

    # ---- 輔助

    def primary_pp(self, runner_key: str) -> list[dict]:
        rows = [p for p in self.pp_by.get(runner_key, []) if p["is_primary"]]
        return sorted(rows, key=lambda p: p["pp_seq"])

    def latest_obs(self, runner_key: str, field_class: str) -> list[dict]:
        rows = [o for o in self.obs_by.get(runner_key, []) if o["field_class"] == field_class and o["is_latest"]]
        return sorted(rows, key=lambda o: (o["rating_system"] or "", o["source_id"], o["obs_id"]))

    def systems(self, field_class: str) -> list[str]:
        return sorted({o["rating_system"] for o in self.t["observations"] if o["field_class"] == field_class and o["rating_system"]})

    def runner_conflicts(self, runner: dict) -> list[dict]:
        """與該匹馬有關的衝突：本馬（含往績 runner_key@日期）、所屬場次的場次級衝突、以本馬為候選的待覆核配對。"""
        out = []
        rk, rr, hid = runner["runner_key"], runner["race_ref"], runner["horse_id"]
        for c in self.conflicts:
            ek = c["entity_key"] or ""
            if ek == rk or ek.startswith(rk + "@"):
                out.append(c)
            elif ek == rr and c["race_ref"] == rr:
                out.append(c)
            elif c["code"] == "ALIAS_PENDING" and hid in (c["value_b"] or "").split(";"):
                out.append(c)
        return out

    def open_conflicts(self, runner: dict) -> str:
        codes = {c["code"] for c in self.runner_conflicts(runner) if c["severity"] != "INFO" and not c["resolved_by"]}
        return ";".join(sorted(codes))

    def banner(self) -> list[str]:
        L = []
        if self.status == "FROZEN":
            L.append("> 狀態：**正式凍結（FROZEN）**")
        else:
            reasons = "、".join(self.manifest["freeze_gate"]["blocking"]) or "—"
            L.append(f"> 狀態：**診斷報告—未凍結（BLOCKED）**；關鍵衝突：{reasons}。本包不能當作完整驗收通過。")
        if self.synthetic:
            L.append(">")
            L.append("> **SYNTHETIC — 非真實資料，只作程式示範／測試。**")
        return L

    # ---- runners.csv

    def runners_csv(self) -> bytes:
        off_sys = self.systems("OFFICIAL_RATING")
        com_sys = self.systems("COMMERCIAL_RATING")
        odd_sys = self.systems("ODDS")
        cols = list(BASE_COLUMNS)
        cols += [f"official_rating[{s}]" for s in off_sys] + (["official_rating_available_at"] if off_sys else [])
        cols += [f"rating[{s}]" for s in com_sys]
        for s in odd_sys:
            cols += [f"odds[{s}]", f"odds[{s}]_available_at"]
        cols += TAIL_COLUMNS
        for c in cols:
            low = c.lower()
            if any(w in low for w in FORBIDDEN_COLUMN_WORDS):
                raise IntegrityError(f"研究包欄位 {c!r} 含禁用字（賽果／排名／分數）")
        rows = []
        for r in sorted(self.runners, key=lambda r: (self._race_sort(r["race_ref"]), _num(r["saddle_display"]))):
            race = self.race_by.get(r["race_ref"], {})
            pps = self.primary_pp(r["runner_key"])
            shown = pps[: self.max_pp]
            last = pps[0] if pps else None
            d = {
                "race_id": race.get("race_id") or race.get("race_ref"),
                "local_race_no": race.get("local_race_no"),
                "hkjc_simulcast_code": race.get("hkjc_simulcast_code"),
                "hkjc_race_no": race.get("hkjc_race_no"),
                "venue": race.get("venue_name"),
                "local_date": race.get("local_date"),
                "post_time_sast": race.get("post_time_local"),
                "post_time_hkt": race.get("post_time_hkt"),
                "distance_m": race.get("distance_m"),
                "surface_raw": race.get("surface_raw_local") or race.get("surface_raw_hkjc"),
                "class_raw": race.get("class_raw_local") or race.get("class_raw_hkjc"),
                "saddle_no": r["saddle_hkjc"],
                "saddle_no_local": r["saddle_local"],
                "horse_name_hkjc": r["horse_name_hkjc"],
                "horse_name_local": r["horse_name_local"],
                "horse_name_zh": r["horse_name_zh"],
                "horse_id": r["horse_id"],
                "identity_scope": r["identity_scope"],
                "status_resolved": r["status_resolved"],
                "status_hkjc": r["status_hkjc"],
                "status_local": r["status_local"],
                "draw_local": r["draw_local"],
                "draw_hkjc": r["draw_hkjc"],
                "weight_local": _w(r["weight_local_raw"], r["weight_local_unit"]),
                "weight_hkjc": _w(r["weight_hkjc_raw"], r["weight_hkjc_unit"]),
                "jockey_local": r["jockey_local"],
                "jockey_hkjc": r["jockey_hkjc"],
                "trainer_local": r["trainer_local"],
                "trainer_hkjc": r["trainer_hkjc"],
            }
            offs = self.latest_obs(r["runner_key"], "OFFICIAL_RATING")
            for s in off_sys:
                vals = [o for o in offs if o["rating_system"] == s]
                d[f"official_rating[{s}]"] = " | ".join(o["value_raw"] for o in vals) or None
            if off_sys:
                d["official_rating_available_at"] = " | ".join(iso_z(o["available_at_utc"]) for o in offs) or None
            coms = self.latest_obs(r["runner_key"], "COMMERCIAL_RATING")
            for s in com_sys:
                vals = [o for o in coms if o["rating_system"] == s]
                d[f"rating[{s}]"] = " | ".join(f"{o['value_raw']}" + (f"（{o['source_id']}）" if len(vals) > 1 else "") for o in vals) or None
            odds = self.latest_obs(r["runner_key"], "ODDS")
            for s in odd_sys:
                vals = [o for o in odds if o["rating_system"] == s]
                d[f"odds[{s}]"] = " | ".join(o["value_raw"] for o in vals) or None
                d[f"odds[{s}]_available_at"] = " | ".join(iso_z(o["available_at_utc"]) for o in vals) or None
            d["pp_available_n"] = len(pps)
            d["pp_shown_n"] = len(shown)
            d["last5_positions"] = "/".join(p["finish_pos_raw"] for p in shown) or None
            d["last_run_local_date"] = last["run_local_date"] if last else None
            ld = race.get("local_date")
            d["days_since_last_run"] = (ld - last["run_local_date"]).days if last and isinstance(ld, date) else None
            d["open_conflicts"] = self.open_conflicts(r) or None
            rows.append([_u(d.get(c)) for c in cols])
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(cols)
        w.writerows(rows)
        return buf.getvalue().encode("utf-8-sig")

    @property
    def max_pp(self) -> int:
        return int(self.manifest["max_pp"])

    def _race_sort(self, ref):
        r = self.race_by.get(ref, {})
        return (r.get("hkjc_simulcast_code") or "", r.get("hkjc_race_no") or 0, ref)

    # ---- research.md

    def research_md(self) -> str:
        m = self.manifest
        L = [f"# 研究包｜{m['meeting_key']}｜{'、'.join(m['race_refs']) or '（沒有可列出的場次）'}", ""]
        L += self.banner()
        L += [
            "",
            f"- 快照：`{m['snapshot_id']}`（content_hash `{m['content_hash'][:12]}`）",
            f"- 截止時間：UTC {m['as_of']['utc']}｜HKT {m['as_of']['hkt']}｜當地 {m['as_of']['local'] or UNKNOWN}",
            "- 收錄規則：只收截止前可證明可用（available_at ≤ 截止）的資料；不含目標場次賽果；往績必須早於該場開跑。",
            "- 缺值一律寫「未知」，不以 0、平均或推測補齊。官方評分、商業評分及賠率分開列出，不換算、不合成。",
            "",
        ]
        if not self.races:
            L += ["## 沒有可列出的場次", "", "截止前沒有可證明可用的 HKJC 排位表版本，因此不能列出賽前名單。詳見 quality.md。", ""]
        for race in self.races:
            L += self._race_section(race)
        L += ["## 未啟用模組", ""]
        for mod in m["disabled_modules"]:
            L.append(f"- {mod['label']}（{mod['name']}）：未啟用")
        L.append("")
        return "\n".join(L)

    def _race_section(self, race: dict) -> list[str]:
        L = [
            f"## 場次 {race['race_ref']}｜HKJC {race['hkjc_simulcast_code']}-{race['hkjc_race_no']}｜本地 Race {_u(race['local_race_no'])}",
            "",
            "| 項目 | HKJC | 本地官方 | 採用值 |",
            "|---|---|---|---|",
            f"| 馬場 | {race['venue_name']} | {race['venue_name'] if race['local_source_file_id'] else UNKNOWN} | {race['venue_name']} |",
            f"| 當地賽日 | — | {_u(race['local_date'])} | {_u(race['local_date'])} |",
            f"| 開跑（UTC） | {iso_z(race['post_time_hkjc_utc'])} | {_u(iso_z(race['post_time_local_official_utc']))} | {iso_z(race['post_time_utc'])}（{_u(race['post_time_source'])}） |",
            f"| 開跑（HKT／當地） | {fmt_in_tz(race['post_time_hkjc_utc'], HK_TZ)} | {_u(race['post_time_local'])} | HKT {race['post_time_hkt']}／當地 {race['post_time_local']} |",
            f"| 途程（米） | {_u(race['distance_hkjc'])} | {_u(race['distance_local'])} | {race['distance_m']} |",
            f"| 場地／跑道 | {_md(race['surface_raw_hkjc'])}／{_md(race['course_raw_hkjc'])} | {_md(race['surface_raw_local'])}／{_md(race['course_raw_local'])} | 原文並列 |",
            f"| 級別 | {_md(race['class_raw_hkjc'])} | {_md(race['class_raw_local'])} | 原文並列 |",
            f"| 賽名 | {_md(race['race_name_hkjc'])} | {_md(race['race_name_local'])} | 原文並列 |",
            f"| 身份核對 | — | — | {race['identity_status']}（{_u(race['map_method'])}） |",
            "",
            "### 出賽表",
            "",
            "| 馬號 | 馬名（HKJC） | 馬名（本地） | 中文名 | 狀態 | 檔位 本地／HKJC | 負磅 本地／HKJC | 騎師 本地／HKJC | 練馬師 本地／HKJC | 官方評分 | 截止前往績 |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        runners = sorted((r for r in self.runners if r["race_ref"] == race["race_ref"]), key=lambda r: _num(r["saddle_display"]))
        for r in runners:
            offs = self.latest_obs(r["runner_key"], "OFFICIAL_RATING")
            off_txt = " | ".join(f"{o['value_raw']}（{o['rating_system']}）" for o in offs) or None
            n_pp = len(self.primary_pp(r["runner_key"]))
            L.append(
                f"| {_md(r['saddle_hkjc'])} | {_md(r['horse_name_hkjc'])} | {_md(r['horse_name_local'])} | {_md(r['horse_name_zh'])} | "
                f"{_md(r['status_resolved'])} | {_md(r['draw_local'])}／{_md(r['draw_hkjc'])} | "
                f"{_md(_w(r['weight_local_raw'], r['weight_local_unit']))}／{_md(_w(r['weight_hkjc_raw'], r['weight_hkjc_unit']))} | "
                f"{_md(r['jockey_local'])}／{_md(r['jockey_hkjc'])} | {_md(r['trainer_local'])}／{_md(r['trainer_hkjc'])} | "
                f"{_md(off_txt)} | {n_pp} 次 |"
            )
        L.append("")
        L.append("### 逐匹資料")
        L.append("")
        for r in runners:
            L += self._runner_section(r)
        return L

    def _runner_section(self, r: dict) -> list[str]:
        name = r["horse_name_hkjc"] or r["horse_name_local"]
        L = [f"#### {_u(r['saddle_hkjc'])} {name}", ""]
        L.append(
            f"- 身份：`{r['horse_id']}`（{'跨場身份' if r['identity_scope'] == 'CROSS_RACE' else '只限本場身份'}；出生季 {_u(r['birth_cohort'])}；後綴 {r['eff_suffix']}）"
        )
        L.append(f"- 出賽狀態：{_u(r['status_resolved'])}（HKJC {_u(r['status_hkjc'])}／本地 {_u(r['status_local'])}）")
        pps = self.primary_pp(r["runner_key"])
        shown = pps[: self.max_pp]
        if not pps:
            L.append("- 往績：無已知往績（截止前可用 0 次）")
        else:
            note = f"截止前可用 {len(pps)} 次" + ("" if len(pps) >= self.max_pp else f"，不足 {self.max_pp} 次")
            L.append(f"- 往績：列出最近 {len(shown)} 次（{note}）")
            L.append("")
            L.append("| # | 日期 | 馬場 | 途程 | 場地／跑道 | 場地狀況 | 級別 | 名次／出馬 | 頭馬距離 | 負磅 | 檔位 | 騎師 | 當仗評分 | 來源 |")
            L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
            for p in shown:
                L.append(
                    f"| {p['pp_seq']} | {p['run_local_date']} | {_md(p['run_venue_raw'])} | {p['distance_m']} | "
                    f"{_md(p['surface_raw'])}／{_md(p['course_raw'])} | {_md(p['going_raw'])} | {_md(p['class_raw'])} | "
                    f"{_md(p['finish_pos_raw'])}／{_md(p['field_size'])} | {_md(p['margin_raw'])} | {_md(_w(p['weight_raw'], p['weight_unit']))} | "
                    f"{_md(p['draw'])} | {_md(p['jockey_raw'])} | {_md(p['official_rating_at_run_raw'])} | "
                    f"{p['source_id']}（{_md(p['source_locator'])}；可用 {iso_z(p['available_at_utc'])}，{p['available_at_basis']}{('／' + p['evidence_grade']) if p['evidence_grade'] else ''}） |"
                )
            L.append("")
        for fc, label in (("OFFICIAL_RATING", "官方評分"), ("COMMERCIAL_RATING", "商業評分"), ("ODDS", "賠率")):
            rows = self.latest_obs(r["runner_key"], fc)
            if rows:
                for o in rows:
                    L.append(
                        f"- {label}［{o['rating_system']}］：{o['value_raw']}（{o['source_id']}；可用 {iso_z(o['available_at_utc'])}；{_md(o['source_locator'])}）"
                    )
            else:
                L.append(f"- {label}：{UNKNOWN}")
        stats = [
            s for s in self.t["connection_stats"]
            if (s["jockey_id"] and s["jockey_id"] == self._rid(r, "jockey_id")) or (s["trainer_id"] and s["trainer_id"] == self._rid(r, "trainer_id"))
        ]
        if stats:
            for s in sorted(stats, key=lambda s: (s["subject_type"], s["definition_key"], s["stat_id"])):
                who = s["jockey_name_raw"] or ""
                if s["trainer_name_raw"]:
                    who = (who + "／" if who else "") + s["trainer_name_raw"]
                period = s["period_label_raw"] or f"{s['period_start']}–{s['period_end']}"
                flag = "" if s["definition_status"] == "CONFIRMED" else "（口徑未確認）"
                L.append(
                    f"- 騎練統計［{s['subject_type']}］{who}：口徑 {s['definition_key']}{flag}；觀察期 {period}；出賽 {s['starts']}；勝出 {s['wins']}"
                    f"{'' if s['places'] is None else '；位置 ' + str(s['places'])}（{s['source_id']}）"
                )
        else:
            L.append(f"- 騎練統計：{UNKNOWN}")
        ops = [o for o in self.obs_by.get(r["runner_key"], []) if o["field_class"] == "OPINION"]
        for o in sorted(ops, key=lambda o: (o["available_at_utc"], o["obs_id"])):
            L.append(f"- 媒體觀點（{o['field']}；{o['source_id']}；公布／可用 {iso_z(o['available_at_utc'])}）：{_md(o['value_raw'])}")
        oc = self.open_conflicts(r)
        if oc:
            L.append(f"- 未解決衝突：{oc}（見 quality.md）")
        L.append("")
        return L

    def _rid(self, r: dict, key: str):
        return r.get(key)

    # ---- quality.md

    def quality_md(self) -> str:
        m = self.manifest
        L = [f"# 資料質素報告｜{m['snapshot_id']}", ""]
        L += self.banner()
        L += ["", "## 1. 凍結閘門", ""]
        gate = m["freeze_gate"]
        L.append(f"- 結果：{gate['status']}")
        L.append(f"- 阻止凍結的關鍵衝突：{gate['n_blocking']}（{'、'.join(gate['blocking']) or '無'}）")
        L.append(f"- 截止時間：UTC {m['as_of']['utc']}｜HKT {m['as_of']['hkt']}；範圍內最早開跑：{m['min_post_time_utc'] or UNKNOWN}")
        L.append("")
        conf = self.t["conflicts"]
        for sev, title in (("CRITICAL", "2. 關鍵衝突"), ("WARNING", "3. 警告"), ("INFO", "3a. 資訊")):
            rows = [c for c in conf if c["severity"] == sev]
            L += [f"## {title}", ""]
            if not rows:
                L += ["沒有。", ""]
                continue
            L.append("| 代碼 | 範圍 | 欄位 | 值 A | 來源 A | 出處 A | 值 B | 來源 B | 出處 B | 已解決 | 說明 |")
            L.append("|---|---|---|---|---|---|---|---|---|---|---|")
            for c in rows:
                L.append(
                    f"| {c['code']} | {_md(c['entity_key'] or c['race_ref'])} | {_md(c['field'])} | {_md(c['value_a'])} | {_md(c['src_a'])} | {_md(c['ref_a'])} | "
                    f"{_md(c['value_b'])} | {_md(c['src_b'])} | {_md(c['ref_b'])} | {_md(c['resolved_by']) if c['resolved_by'] else '否'} | {_md(c['message'])} |"
                )
            L.append("")
        L += ["## 4. 逐匹核對（HKJC 對本地官方：馬名、馬號、出賽狀態）", ""]
        allr = sorted(self.t["runners"], key=lambda r: (self._race_sort(r["race_ref"]), _num(r["saddle_display"])))
        if allr:
            L.append("| 場次 | 馬號 HKJC／本地 | 馬名 HKJC | 馬名 本地 | 狀態 HKJC／本地 | 配對 | 判定 |")
            L.append("|---|---|---|---|---|---|---|")
            for r in allr:
                L.append(
                    f"| {r['race_ref']} | {_md(r['saddle_hkjc'])}／{_md(r['saddle_local'])} | {_md(r['horse_name_hkjc'])} | {_md(r['horse_name_local'])} | "
                    f"{_md(r['status_hkjc'])}／{_md(r['status_local'])} | {r['pairing']} | {self._verdict(r)} |"
                )
        else:
            L.append("沒有可核對的馬匹。")
        L.append("")
        pend = [a for a in self.t["aliases"] if a["match_status"] in ("PROPOSED", "AMBIGUOUS", "UNMATCHED", "REJECTED")]
        L += ["## 5. 待覆核／歧義／不連結的配對", ""]
        if pend:
            L.append("| alias_key | 類型 | 來源 | 原名 | 狀態 | 候選 |")
            L.append("|---|---|---|---|---|---|")
            for a in sorted(pend, key=lambda a: a["alias_key"]):
                L.append(f"| {a['alias_key']} | {_md(a['entity_type'])} | {_md(a['source_id'])} | {_md(a['raw_name'])} | {a['match_status']} | {_md(a['candidate_ids'])} |")
        else:
            L.append("沒有。")
        L.append("")
        L += ["## 6. 覆蓋矩陣", ""]
        if self.runners:
            L.append("| 馬號 | 馬名 | HKJC | 本地官方 | 往績數 | 官方評分 | 商業評分 | 賠率 | 騎練統計 | 觀點 |")
            L.append("|---|---|---|---|---|---|---|---|---|---|")
            for r in sorted(self.runners, key=lambda r: (self._race_sort(r["race_ref"]), _num(r["saddle_display"]))):
                obs = self.obs_by.get(r["runner_key"], [])
                has = lambda fc: "✓" if any(o["field_class"] == fc for o in obs) else "—"  # noqa: E731
                st = any(
                    (s["jockey_id"] and s["jockey_id"] == r["jockey_id"]) or (s["trainer_id"] and s["trainer_id"] == r["trainer_id"])
                    for s in self.t["connection_stats"]
                )
                L.append(
                    f"| {_md(r['saddle_hkjc'])} | {_md(r['horse_name_hkjc'])} | {'✓' if r['hkjc_runner_row_id'] else '—'} | "
                    f"{'✓' if r['local_runner_row_id'] else '—'} | {len(self.primary_pp(r['runner_key']))} | {has('OFFICIAL_RATING')} | "
                    f"{has('COMMERCIAL_RATING')} | {has('ODDS')} | {'✓' if st else '—'} | {has('OPINION')} |"
                )
        else:
            L.append("沒有可列出的馬匹。")
        L.append("")
        L += ["## 7. 排除統計（截止前可用但按規則排除）", ""]
        ex: dict[tuple, int] = {}
        for x in self.t["exclusions"]:
            ex[(x["table_name"], x["reason"])] = ex.get((x["table_name"], x["reason"]), 0) + 1
        if ex:
            L.append("| 表 | 原因 | 列數 |")
            L.append("|---|---|---|")
            for (tb, rs), n in sorted(ex.items()):
                L.append(f"| {tb} | {rs} | {n} |")
        else:
            L.append("沒有。")
        L.append("")
        L.append("截止後才可用、或無法證明可用時間的資料不屬快照內容，數量見 `racedeck validate --as-of` 報告。")
        L.append("")
        L += ["## 8. 輸入來源及可用時間證據", ""]
        L.append("| source_file_id | kind | 來源 | 原檔名 | SHA-256 前 12 位 |")
        L.append("|---|---|---|---|---|")
        for i in m["inputs"]:
            L.append(f"| {i['source_file_id']} | {i['kind']} | {i['source_id']} | {_md(i['original_name'])} | {i['file_sha256'][:12]} |")
        L.append("")
        ev = self.t["evidence"]
        if ev:
            L.append("| PDF | 擷取方法 | 擷取時間（UTC） | HTTP | Last-Modified | 公布時間證據 | 等級 | 出處 |")
            L.append("|---|---|---|---|---|---|---|---|")
            for e in sorted(ev, key=lambda e: (e["pdf_original_name"] or "", e["acq_id"])):
                L.append(
                    f"| {_md(e['pdf_original_name'])} | {_md(e['method'])} | {_md(iso_z(e['fetched_at_utc']))} | {_md(e['http_status'])} | "
                    f"{_md(e['last_modified_raw'])} | {_md(iso_z(e['published_at_utc']))} | {_md(e['evidence_grade'])} | {_md(e['evidence_ref'])} |"
                )
            L.append("")
        L += ["## 9. 資料缺口", ""]
        gaps = self._gaps()
        L += [f"- {g}" for g in gaps] if gaps else ["沒有。"]
        L.append("")
        return "\n".join(L)

    def _verdict(self, r: dict) -> str:
        if r["pairing"] == "HKJC_ONLY":
            return "本地官方沒有此馬" if self.race_by.get(r["race_ref"], {}).get("local_source_file_id") else "本地官方排位表缺"
        if r["pairing"] == "LOCAL_ONLY":
            return "HKJC 名單沒有此馬"
        bad = []
        if r["pairing"] == "NAME_MISMATCH":
            bad.append("馬名")
        if (r["saddle_hkjc"] or "").strip().lstrip("0") != (r["saddle_local"] or "").strip().lstrip("0"):
            bad.append("馬號")
        if r["status_hkjc"] != r["status_local"]:
            bad.append("狀態")
        return "一致" if not bad else "不一致：" + "、".join(bad)

    def _gaps(self) -> list[str]:
        g = []
        for race in self.races:
            if not race["local_source_file_id"]:
                g.append(f"[MISSING DATA: {race['race_ref']} 截止前可用的本地官方排位表] → 匯入有截止前證據的本地官方排位表")
        for ref in sorted({c["race_ref"] for c in self.conflicts if c["code"] == "TARGET_CARD_UNPROVEN"}):
            g.append(f"[MISSING DATA: {ref} 截止前可證明可用的 HKJC 排位表版本] → 提供有 E1–E4 證據的 HKJC 官方 PDF")
        for r in self.runners:
            if r["status_resolved"] is None:
                g.append(f"[MISSING DATA: {r['runner_key']} 截止時的出賽狀態（兩來源不一致或缺）]")
        return g


def _w(raw, unit):
    if raw is None:
        return None
    return f"{raw} {unit}" if unit else raw


def build_report(ctx: AppContext, snapshot_id: str) -> tuple[str, Path, str]:
    verify_snapshot(ctx, snapshot_id)
    snap_dir = find_snapshot_dir(ctx, snapshot_id)
    pack = Pack(snap_dir)
    files = {
        "runners.csv": pack.runners_csv(),
        "research.md": pack.research_md().encode("utf-8"),
        "quality.md": pack.quality_md().encode("utf-8"),
    }
    snap_manifest_sha = sha256_bytes((snap_dir / "manifest.json").read_bytes())
    pack_manifest = {
        "pack_version": 1,
        "snapshot_id": snapshot_id,
        "snapshot_status": pack.status,
        "snapshot_content_hash": pack.manifest["content_hash"],
        "snapshot_manifest_sha256": snap_manifest_sha,
        "as_of_utc": pack.manifest["as_of"]["utc"],
        "synthetic": pack.synthetic,
        "files": {k: sha256_bytes(v) for k, v in sorted(files.items())},
        "disabled_modules": pack.manifest["disabled_modules"],
        "label": "正式凍結研究包" if pack.status == "FROZEN" else "診斷包（BLOCKED，非完整驗收）",
    }
    files["manifest.json"] = (json.dumps(pack_manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    out = ctx.paths.reports / snapshot_id
    if out.exists():
        same = all((out / k).exists() and (out / k).read_bytes() == v for k, v in files.items())
        if same:
            return pack.status, out, "IDENTICAL_NOOP"
        raise SnapshotImmutableError(f"研究包 {out} 已存在而內容不同；拒絕改寫")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / f".{snapshot_id}.tmp-{os.getpid()}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    try:
        for k, v in files.items():
            (tmp / k).write_bytes(v)
        os.replace(tmp, out)
        for p in out.iterdir():
            os.chmod(p, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)
    return pack.status, out, "CREATED"
