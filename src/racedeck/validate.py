"""validate：全庫（或指定截止時間）核對、衝突、覆核清單、逐匹核對、可用時間統計。"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path

from racedeck import __version__
from racedeck.conflicts import Conflict
from racedeck.context import AppContext
from racedeck.db import fetch_dicts
from racedeck.errors import MissingDataError
from racedeck.identity import BuildResult, MeetingBuilder, Target, meetings_in_db
from racedeck.snapshot import record_findings
from racedeck.timeutil import HK_TZ, fmt_in_tz, iso_z, to_db

FACT_TABLES = ("races", "runners", "past_performances", "observations", "connection_stats")


def write_csv_bom(path: Path, header: list[str], rows: list[list]) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    path.write_bytes(buf.getvalue().encode("utf-8-sig"))


def reconciliation_rows(res: BuildResult) -> list[dict]:
    """V3：逐匹核對 HKJC 與本地官方的馬名、馬號及出賽狀態。"""
    rows = []
    race_hk = {r.race_ref: r.hkjc for r in res.races}
    for t in sorted(res.targets, key=lambda t: (t.race_ref, _num(t.saddle_display), t.pairing)):
        h, l = t.hkjc, t.local
        hr = race_hk.get(t.race_ref) or {}
        name_ok = (h["horse_name_norm"] == l["horse_name_norm"]) if h and l else None
        sad_ok = (h["saddle_no_raw"].strip().lstrip("0") == l["saddle_no_raw"].strip().lstrip("0")) if h and l else None
        st_ok = (h["status"] == l["status"]) if h and l else None
        if h and l:
            bad = [n for n, ok in (("馬名", name_ok), ("馬號", sad_ok), ("狀態", st_ok)) if not ok]
            verdict = "一致" if not bad else "不一致：" + "、".join(bad)
        elif h:
            verdict = "本地官方沒有此馬" if any(r.race_ref == t.race_ref and r.local for r in res.races) else "本地官方排位表缺（場次未核實）"
        else:
            verdict = "HKJC 名單沒有此馬"
        rows.append(
            {
                "race_ref": t.race_ref,
                "hkjc_code": f"{hr.get('hkjc_simulcast_code') or ''}-{hr.get('hkjc_race_no') or ''}",
                "saddle_hkjc": h["saddle_no_raw"] if h else None,
                "saddle_local": l["saddle_no_raw"] if l else None,
                "horse_name_hkjc": h["horse_name_raw"] if h else None,
                "horse_name_local": l["horse_name_raw"] if l else None,
                "status_hkjc": h["status"] if h else None,
                "status_local": l["status"] if l else None,
                "name_match": _yn(name_ok),
                "saddle_match": _yn(sad_ok),
                "status_match": _yn(st_ok),
                "verdict": verdict,
                "hkjc_locator": h["source_locator"] if h else None,
                "local_locator": l["source_locator"] if l else None,
            }
        )
    return rows


def _yn(v):
    return "—" if v is None else ("Y" if v else "N")


def _num(s):
    try:
        return (0, int(s))
    except (TypeError, ValueError):
        return (1, str(s))


def availability_summary(ctx: AppContext, as_of: datetime | None) -> list[dict]:
    out = []
    for table in FACT_TABLES:
        rows = fetch_dicts(
            ctx.con,
            f"SELECT source_id, available_at_basis, evidence_grade, "
            f"count(*) AS n, "
            f"count(*) FILTER (WHERE available_at_utc IS NULL) AS n_null, "
            f"count(*) FILTER (WHERE ? IS NOT NULL AND available_at_utc > ?) AS n_after "
            f"FROM {table} GROUP BY ALL ORDER BY ALL",
            [to_db(as_of), to_db(as_of)],
        )
        for r in rows:
            out.append({"table": table, **r})
    return out


def run_validate(ctx: AppContext, as_of: datetime | None = None, meeting: str | None = None) -> tuple[int, dict, Path]:
    meetings = [meeting] if meeting else meetings_in_db(ctx.con, ctx.cfg)
    results: list[BuildResult] = []
    missing: list[str] = []
    for m in meetings:
        try:
            res = MeetingBuilder(ctx.con, ctx.cfg, m, as_of).build()
        except MissingDataError as exc:
            missing.append(f"{m}：{exc}")
            continue
        results.append(res)
        record_findings(ctx, res, as_of)
    conflicts: list[Conflict] = []
    seen = set()
    for res in results:
        for c in sorted(res.conflicts, key=lambda c: c.sort_key()):
            if c.conflict_id not in seen:
                seen.add(c.conflict_id)
                conflicts.append(c)
    blocking = [c for c in conflicts if c.blocks_freeze]
    out_dir = ctx.paths.validation / ctx.run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv_bom(
        out_dir / "conflicts.csv",
        ["conflict_id", "code", "category", "severity", "race_ref", "entity_key", "field", "value_a", "src_a", "ref_a",
         "value_b", "src_b", "ref_b", "resolved_by", "blocks_freeze", "message"],
        [[c.conflict_id, c.code, c.category, c.severity, c.race_ref, c.entity_key, c.field, c.value_a, c.src_a, c.ref_a,
          c.value_b, c.src_b, c.ref_b, c.resolved_by, c.blocks_freeze, c.message] for c in conflicts],
    )
    queue = []
    alias_meta = {}
    all_alias_keys = sorted({k for res in results for k in res.aliases})
    if all_alias_keys:
        for a in fetch_dicts(ctx.con, "SELECT * FROM entity_aliases WHERE alias_key IN (SELECT unnest(?))", [all_alias_keys]):
            alias_meta[a["alias_key"]] = a
    for res in results:
        for k, a in sorted(res.aliases.items()):
            if a["match_status"] in ("PROPOSED", "AMBIGUOUS", "UNMATCHED"):
                m = alias_meta.get(k, {})
                queue.append(["", k, "", "", "", "", "", m.get("entity_type"), m.get("raw_name"), m.get("source_id"),
                              a["candidate_ids"], "", "", a["match_status"]])
    for c in blocking:
        if c.resolvable_by:
            queue.append(["", c.conflict_id, "", "", "", "", "", c.code, c.entity_key, f"{c.src_a}／{c.src_b}", "",
                          c.value_a, c.value_b, f"可用決議：{'/'.join(c.resolvable_by)}；{c.message}"])
    write_csv_bom(
        out_dir / "review_queue.csv",
        ["decision_type", "target_key", "internal_id", "chosen_source_id", "reviewer", "reviewed_at", "note",
         "ctx_entity_type", "ctx_raw_name", "ctx_source", "ctx_candidates", "ctx_value_a", "ctx_value_b", "ctx_reason"],
        queue,
    )
    recon = [r for res in results for r in reconciliation_rows(res)]
    write_csv_bom(
        out_dir / "reconciliation.csv",
        list(recon[0].keys()) if recon else ["race_ref"],
        [list(r.values()) for r in recon],
    )
    avail = availability_summary(ctx, as_of)
    n_results = int(ctx.con.execute("SELECT count(*) FROM race_results").fetchone()[0])
    md = _markdown(ctx, as_of, meetings, results, conflicts, recon, queue, avail, missing, n_results)
    (out_dir / "validation.md").write_text(md, encoding="utf-8", newline="\n")
    summary = {
        "critical": sum(1 for c in conflicts if c.severity == "CRITICAL"),
        "blocking": len(blocking),
        "warning": sum(1 for c in conflicts if c.severity == "WARNING"),
        "info": sum(1 for c in conflicts if c.severity == "INFO"),
        "meetings": len(results),
        "missing": missing,
        "review_items": len(queue),
    }
    exit_code = 2 if blocking else (1 if missing and not results else 0)
    return exit_code, summary, out_dir


def _markdown(ctx, as_of, meetings, results, conflicts, recon, queue, avail, missing, n_results) -> str:
    L = []
    L.append(f"# 驗證報告｜{ctx.run_id}")
    L.append("")
    L.append(f"- 程式版本：{__version__}（指紋 {ctx.code['fingerprint'][:12]}）")
    L.append(f"- 截止時間：{'未指定（全部資料，只作核對，不等於賽前快照）' if as_of is None else iso_z(as_of) + '｜HKT ' + fmt_in_tz(as_of, HK_TZ)}")
    L.append(f"- 賽日：{', '.join(meetings) or '（無）'}")
    L.append(f"- 目標場次賽果表 race_results：{n_results} 列（快照不讀此表）")
    L.append("")
    if missing:
        L.append("## 資料缺口")
        for m in missing:
            L.append(f"- {m}")
        L.append("")
    for res in results:
        L.append(f"## 賽日 {res.meeting_key}")
        L.append("")
        if res.unproven_files:
            L.append("截止前沒有可證明可用的 HKJC 排位表版本：")
            for f in res.unproven_files:
                L.append(f"- {f['source_file_id']}：captured {iso_z(f['captured_at_utc'])}；published {iso_z(f['published_at_utc']) or '—'}；證據 {f['evidence_grade'] or 'NONE'}")
            L.append("")
        if res.races:
            L.append("| 場次 | HKJC | 本地場次 | 身份 | 對位方法 | 開跑（HKT） | 途程 |")
            L.append("|---|---|---|---|---|---|---|")
            for r in res.races:
                L.append(f"| {r.race_ref} | {r.hkjc['hkjc_simulcast_code']}-{r.hkjc['hkjc_race_no']} | "
                         f"{(r.local or {}).get('local_race_no') or '未知'} | {r.identity_status} | {r.method or '—'} | "
                         f"{fmt_in_tz(r.post_time_utc, HK_TZ)} | {r.distance_m} |")
            L.append("")
    L.append("## 衝突")
    L.append("")
    if not conflicts:
        L.append("沒有衝突。")
    else:
        L.append("| 嚴重度 | 代碼 | 範圍 | 欄位 | 值 A（來源） | 值 B（來源） | 阻止凍結 | 說明 |")
        L.append("|---|---|---|---|---|---|---|---|")
        for c in conflicts:
            L.append(f"| {c.severity} | {c.code} | {c.entity_key or c.race_ref or ''} | {c.field or ''} | "
                     f"{_md(c.value_a)}（{c.src_a or '—'}） | {_md(c.value_b)}（{c.src_b or '—'}） | "
                     f"{'是' if c.blocks_freeze else '否'} | {_md(c.message)} |")
    L.append("")
    L.append("## 逐匹核對（HKJC 對本地官方）")
    L.append("")
    if recon:
        L.append("| 場次 | 馬號 HKJC／本地 | 馬名 HKJC | 馬名 本地 | 狀態 HKJC／本地 | 判定 |")
        L.append("|---|---|---|---|---|---|")
        for r in recon:
            L.append(f"| {r['race_ref']} | {r['saddle_hkjc'] or '—'}／{r['saddle_local'] or '—'} | {_md(r['horse_name_hkjc'])} | "
                     f"{_md(r['horse_name_local'])} | {r['status_hkjc'] or '—'}／{r['status_local'] or '—'} | {r['verdict']} |")
    else:
        L.append("（沒有可核對的馬匹）")
    L.append("")
    L.append(f"## 待覆核項目：{len(queue)}（見 review_queue.csv；填 decision_type 等欄後可直接以 --kind manual_decisions 匯入）")
    L.append("")
    L.append("## 可用時間統計（按表、來源、依據）")
    L.append("")
    L.append("| 表 | 來源 | 依據 | 證據 | 列數 | available_at 為 NULL | 晚於截止 |")
    L.append("|---|---|---|---|---|---|---|")
    for a in avail:
        L.append(f"| {a['table']} | {a['source_id']} | {a['available_at_basis'] or '—'} | {a['evidence_grade'] or '—'} | {a['n']} | {a['n_null']} | {a['n_after'] if as_of else '—'} |")
    L.append("")
    return "\n".join(L)


def _md(v) -> str:
    if v is None:
        return "—"
    return str(v).replace("|", "／").replace("\n", " ")
