"""racedeck CLI：import／validate／snapshot／report。

Exit code：0 成功或 no-op｜1 輸入／用法錯誤｜2 有關鍵衝突（validate 發現或 snapshot 被阻）｜3 不可變／完整性違規。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from racedeck import __version__
from racedeck.context import open_context
from racedeck.errors import RaceDeckError
from racedeck.timeutil import TimeParseError, iso_z, parse_dt_offset


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="racedeck", description="海外賽馬賽前研究庫（南非馬 Flat MVP）")
    p.add_argument("--version", action="version", version=f"racedeck {__version__}")
    p.add_argument("--root", default=".", help="資料根（data/、out/ 所在），預設目前目錄")
    p.add_argument("--config", default=None, help="config 目錄，預設 ./config")
    p.add_argument("--db", default=None, help="資料庫路徑，預設 <root>/data/db/racedeck.duckdb")
    sub = p.add_subparsers(dest="command", required=True)

    pi = sub.add_parser("import", help="匯入 CSV／PDF（相同內容重複匯入為 no-op）")
    pi.add_argument("--kind", help="hkjc_pdf, local_pdf, hkjc_racecard, local_racecard, past_performances, observations, connection_stats, target_results, manual_decisions, acquisition_log")
    pi.add_argument("--source", help="來源 ID（config/sources.csv）")
    pi.add_argument("--batch", help="匯入計劃 CSV（kind,source_id,path）")
    pi.add_argument("--dry-run", action="store_true", help="只驗證，不寫入")
    pi.add_argument("files", nargs="*")

    pv = sub.add_parser("validate", help="核對衝突、配對、可用時間；或核對快照完整性")
    pv.add_argument("--as-of", help="截止時間（必須帶偏移，例如 2026-11-28T21:00:00+08:00）")
    pv.add_argument("--meeting", help="只核對指定賽日，例如 ZA-TUR-20261128")
    pv.add_argument("--snapshot", help="核對指定快照的檔案雜湊及 content_hash")

    ps = sub.add_parser("snapshot", help="按截止時間建快照（關鍵衝突時只出診斷）")
    ps.add_argument("--meeting", required=True)
    ps.add_argument("--as-of", required=True)
    ps.add_argument("--race", action="append", help="只包括指定 race_id（可重複）")

    pr = sub.add_parser("report", help="由快照產生研究包")
    pr.add_argument("--snapshot", required=True)
    return p


def _as_of(text: str | None):
    if text is None:
        return None
    try:
        return parse_dt_offset(text)
    except TimeParseError as exc:
        raise RaceDeckError(f"--as-of 無效：{exc}") from exc


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    config_dir = Path(args.config) if args.config else Path.cwd() / "config"
    try:
        ctx = open_context(Path(args.root), config_dir, Path(args.db) if args.db else None)
    except RaceDeckError as exc:
        print(f"ERROR {exc}")
        print(f"exit={exc.exit_code}")
        return exc.exit_code
    argd = {k: v for k, v in vars(args).items()}
    try:
        if args.command == "import":
            return _cmd_import(ctx, args, argd)
        if args.command == "validate":
            return _cmd_validate(ctx, args, argd)
        if args.command == "snapshot":
            return _cmd_snapshot(ctx, args, argd)
        if args.command == "report":
            return _cmd_report(ctx, args, argd)
        return 1
    except RaceDeckError as exc:
        print(f"ERROR {exc}")
        print(f"exit={exc.exit_code}")
        ctx.log_run(args.command, argd, "ERROR", exc.exit_code, {"error": str(exc)})
        return exc.exit_code
    finally:
        ctx.close()


def _cmd_import(ctx, args, argd) -> int:
    from racedeck.importer import Importer

    imp = Importer(ctx)
    if args.batch:
        outcomes = imp.import_batch(Path(args.batch), dry_run=args.dry_run)
    else:
        if not (args.kind and args.source and args.files):
            raise RaceDeckError("import 需要 --kind、--source 及檔案；或用 --batch")
        outcomes = [imp.import_file(args.kind, args.source, Path(f), dry_run=args.dry_run) for f in args.files]
    counts = {"IMPORTED": 0, "NOOP": 0, "REJECTED": 0, "VALID": 0}
    for o in outcomes:
        counts[o.status] += 1
        print(o.line())
        for e in o.errors[:10]:
            print(f"    第 {e.row_no} 列 {e.column}：{e.message}")
        if len(o.errors) > 10:
            print(f"    …另有 {len(o.errors) - 10} 項（見錯誤報告）")
        for w in o.warnings[:5]:
            print(f"    警告 第 {w.row_no} 列 {w.column}：{w.message}")
    code = 1 if counts["REJECTED"] else 0
    summary = f"imported={counts['IMPORTED']} noop={counts['NOOP']} rejected={counts['REJECTED']}"
    if args.dry_run:
        summary += f" valid={counts['VALID']}"
    print(f"{summary} exit={code}")
    ctx.log_run(
        "import", argd, "REJECTED" if code else ("NOOP" if counts["IMPORTED"] == 0 and not args.dry_run else "IMPORTED"), code,
        {"outcomes": [{"status": o.status, "kind": o.kind, "file": o.path, "sf": o.source_file_id} for o in outcomes]},
    )
    return code


def _cmd_validate(ctx, args, argd) -> int:
    if args.snapshot:
        from racedeck.snapshot import verify_snapshot

        info = verify_snapshot(ctx, args.snapshot)
        print(f"integrity=OK snapshot={info['snapshot_id']} status={info['status']} content_hash={info['content_hash']} files={info['files']} exit=0")
        ctx.log_run("validate", argd, "VALIDATED", 0, {"integrity": "OK"})
        return 0
    from racedeck.validate import run_validate

    code, s, out = run_validate(ctx, _as_of(args.as_of), args.meeting)
    for m in s["missing"]:
        print(f"MISSING {m}")
    print(
        f"critical={s['critical']} blocking={s['blocking']} warning={s['warning']} info={s['info']} "
        f"review_items={s['review_items']} out={ctx.paths.rel(out)} exit={code}"
    )
    ctx.log_run("validate", argd, "VALIDATED", code, s)
    return code


def _cmd_snapshot(ctx, args, argd) -> int:
    from racedeck.snapshot import build_snapshot

    as_of = _as_of(args.as_of)
    out = build_snapshot(ctx, args.meeting, as_of, args.race)
    runners = [t for t in out.res.targets if t.pairing != "LOCAL_ONLY"]
    scratched = sum(1 for t in runners if t.status_resolved == "SCRATCHED")
    code = 0 if out.status == "FROZEN" else 2
    for c in out.res.blocking:
        print(f"  CRITICAL {c.code} {c.entity_key or c.race_ref}: A={c.value_a!r}({c.src_a}) B={c.value_b!r}({c.src_b}) {c.message}")
    if out.res.skipped_races:
        print(f"  NOTICE 沒有列入（截止前沒有可證明可用的 HKJC 排位表版本）：{', '.join(out.res.skipped_races)}")
    print(
        f"status={out.status} write={out.write} snapshot={out.snapshot_id} as_of={iso_z(as_of)} runners={len(runners)} "
        f"scratched={scratched} pp={len(out.res.pp)} obs={len(out.res.obs)} stats={len(out.res.stats)} "
        f"critical={len(out.res.blocking)} path={ctx.paths.rel(out.path)} exit={code}"
    )
    ctx.log_run("snapshot", argd, out.status if out.write == "CREATED" else "IDENTICAL_NOOP", code,
                {"snapshot_id": out.snapshot_id, "content_hash": out.content_hash})
    return code


def _cmd_report(ctx, args, argd) -> int:
    from racedeck.report import build_report

    status, out, write = build_report(ctx, args.snapshot)
    print(f"report={ctx.paths.rel(out)} status={status} write={write} files=4 exit=0")
    ctx.log_run("report", argd, write, 0, {"snapshot_id": args.snapshot, "status": status})
    return 0


if __name__ == "__main__":
    sys.exit(main())
