"""匯入：讀檔、逐格驗證、封存、去重、單一交易寫入。

- 內容指紋已存在 → NOOP（任何資料表都不新增，只記 run_log）。
- 任何一格錯誤 → 整檔不寫入，輸出錯誤報告。
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pypdf import PdfReader

from racedeck.config import Source
from racedeck.context import AppContext
from racedeck.db import fetch_dicts, insert_rows
from racedeck.errors import RaceDeckError
from racedeck.hashing import canonical_json, sha1_b32_bytes, sha256_bytes, short_hash
from racedeck.normalize import (
    birth_cohort,
    effective_suffix,
    normalize_horse,
    normalize_person,
    normalize_saddle,
)
from racedeck.schemas import ALL_KINDS, KINDS, PDF_KINDS, Col
from racedeck.timeutil import (
    HK_TZ,
    TimeParseError,
    as_utc,
    end_of_local_day,
    iso_z,
    local_date_of,
    local_to_utc,
    parse_date,
    parse_dt_offset,
    parse_dt_or_date,
    parse_hhmm,
    parse_http_date,
    parse_wayback_ts,
    to_db,
)

LB_TO_KG = Decimal("0.45359237")
_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")
_WEIGHT_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_B32_RE = re.compile(r"^[A-Z2-7]{32}$")


@dataclass
class Issue:
    row_no: int
    column: str
    value: str | None
    code: str
    message: str


@dataclass
class Outcome:
    status: str
    kind: str
    source_id: str
    path: str
    source_file_id: str | None = None
    n_rows: int = 0
    n_dup_skipped: int = 0
    n_blank_skipped: int = 0
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    error_report: str | None = None
    message: str = ""
    extra: dict = field(default_factory=dict)

    def line(self) -> str:
        if self.status == "IMPORTED":
            s = (
                f"IMPORTED kind={self.kind} source={self.source_id} file={self.path} rows={self.n_rows} "
                f"dup_skipped={self.n_dup_skipped} sf={self.source_file_id}"
            )
            if self.extra.get("pdf_ref"):
                s += f" pdf_ref={self.extra['pdf_ref']} pages={self.extra['pages']}"
            if self.warnings:
                s += f" warnings={len(self.warnings)}"
            return s
        if self.status == "NOOP":
            return f"NOOP kind={self.kind} source={self.source_id} file={self.path} ({self.message})"
        if self.status == "VALID":
            return f"VALID(dry-run) kind={self.kind} source={self.source_id} file={self.path} rows={self.n_rows}"
        return (
            f"REJECTED kind={self.kind} source={self.source_id} file={self.path} errors={len(self.errors)} "
            f"report={self.error_report or '-'} {self.message}"
        ).rstrip()


# ---------------------------------------------------------------- CSV 讀取


def _clean(raw: str | None) -> str | None:
    if raw is None:
        return None
    s = raw.strip()
    return s if s else None


def read_csv_bytes(data: bytes) -> tuple[list[str], list[tuple[int, dict[str, str | None]]], list[Issue]]:
    issues: list[Issue] = []
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RaceDeckError("檔案不是 UTF-8；請在 Excel 另存為「CSV UTF-8（逗號分隔）」") from exc
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows:
        raise RaceDeckError("CSV 是空檔")
    header = [h.strip() for h in rows[0]]
    seen: set[str] = set()
    for h in header:
        if not h:
            issues.append(Issue(1, "(header)", None, "HEADER_BLANK", "表頭有空白欄名"))
        elif h in seen:
            issues.append(Issue(1, h, None, "HEADER_DUPLICATE", f"表頭重複：{h}"))
        seen.add(h)
    records: list[tuple[int, dict[str, str | None]]] = []
    for i, row in enumerate(rows[1:], start=2):
        if all(not (c or "").strip() for c in row):
            continue
        if len(row) > len(header) and any((c or "").strip() for c in row[len(header) :]):
            issues.append(Issue(i, "(row)", None, "EXTRA_CELLS", "此列儲存格多於表頭欄數"))
        rec = {h: _clean(row[j]) if j < len(row) else None for j, h in enumerate(header)}
        records.append((i, rec))
    return header, records, issues


def content_fingerprint_csv(kind: str, source_id: str, header: list[str], records: list) -> str:
    cols = sorted(h for h in header if h)
    payload = {
        "kind": kind,
        "source_id": source_id,
        "columns": cols,
        "rows": [[rec.get(c) for c in cols] for _, rec in records],
    }
    return sha256_bytes(canonical_json(payload).encode("utf-8"))


# ---------------------------------------------------------------- 型別轉換


def _convert(col: Col, raw: str, date_tz: str) -> object:
    t = col.ctype
    if t == "str":
        return raw
    if t == "int":
        if not _INT_RE.match(raw):
            raise ValueError(f"須為整數；收到：{raw!r}")
        return int(raw)
    if t == "decimal":
        if not _DEC_RE.match(raw):
            raise ValueError(f"須為數字；收到：{raw!r}")
        return Decimal(raw.replace(",", "."))
    if t == "date":
        return parse_date(raw)
    if t == "hhmm":
        return parse_hhmm(raw)
    if t == "dt":
        return parse_dt_offset(raw)
    if t == "dt_or_date":
        return parse_dt_or_date(raw, date_tz)
    if t == "enum":
        up = raw.upper()
        if up not in col.enum:
            raise ValueError(f"須為 {'/'.join(col.enum)} 之一；收到：{raw!r}")
        return up
    raise RaceDeckError(f"內部錯誤：未知型別 {t}")


def parse_record(spec: list[Col], row_no: int, rec: dict, errors: list[Issue], date_tz: str) -> dict:
    v: dict = {}
    for col in spec:
        raw = rec.get(col.name)
        if raw is None:
            if col.required:
                errors.append(Issue(row_no, col.name, None, "REQUIRED", f"必填欄 {col.name} 為空"))
            v[col.name] = None
            continue
        try:
            val = _convert(col, raw, date_tz)
        except (ValueError, TimeParseError) as exc:
            errors.append(Issue(row_no, col.name, raw, "TYPE", str(exc)))
            v[col.name] = None
            continue
        if col.ctype == "dt_or_date":
            v[col.name], v[col.name + "__date_only"] = val
        else:
            v[col.name] = val
    return v


def parse_weight(raw: str | None, unit: str | None) -> tuple[Decimal | None, Decimal | None]:
    if raw is None:
        return None, None
    m = _WEIGHT_RE.match(raw)
    if not m:
        return None, None
    value = Decimal(m.group(1).replace(",", ".")).quantize(Decimal("0.01"))
    if unit == "KG":
        return value, value
    if unit == "LB":
        return value, (value * LB_TO_KG).quantize(Decimal("0.01"))
    return value, None


def parse_int_loose(raw: str | None) -> int | None:
    if raw is None:
        return None
    s = raw.strip()
    return int(s) if s.isdigit() else None


def make_race_id(host: str, venue_code: str, local_date, race_no: int) -> str:
    return f"{host}-{venue_code}-{local_date:%Y%m%d}-R{race_no:02d}"


def make_meeting_key(host: str, venue_code: str, local_date) -> str:
    return f"{host}-{venue_code}-{local_date:%Y%m%d}"


def alias_key(entity_type: str, source_id: str, ref_kind: str, ref_value: str) -> str:
    return "A_" + short_hash(entity_type, source_id, ref_kind, ref_value)


# ---------------------------------------------------------------- 匯入器


class Importer:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.cfg = ctx.cfg
        self.con = ctx.con

    # ---- 公開介面

    def import_batch(self, plan_path: Path, dry_run: bool = False) -> list[Outcome]:
        plan_path = Path(plan_path)
        header, records, issues = read_csv_bytes(plan_path.read_bytes())
        errors: list[Issue] = list(issues)
        self._check_header("import_plan", header, errors)
        items = []
        for row_no, rec in records:
            v = parse_record(KINDS["import_plan"], row_no, rec, errors, "UTC")
            items.append((row_no, v))
        if errors:
            raise RaceDeckError(
                "匯入計劃檔有錯：" + "；".join(f"第 {e.row_no} 列 {e.column}：{e.message}" for e in errors)
            )
        outcomes = []
        for _, v in items:
            path = (plan_path.parent / v["path"]).resolve()
            outcomes.append(self.import_file(v["kind"], v["source_id"], path, dry_run=dry_run))
        return outcomes

    def import_file(self, kind: str, source_id: str, path: Path, dry_run: bool = False) -> Outcome:
        path = Path(path)
        shown = self.ctx.paths.rel(path)
        out = Outcome(status="REJECTED", kind=kind, source_id=source_id, path=shown)
        if kind not in ALL_KINDS:
            out.message = f"未知 kind：{kind}（可用：{', '.join(ALL_KINDS)}）"
            return out
        source = self.cfg.sources.get(source_id)
        if source is None:
            out.message = f"未知來源：{source_id}（請在 config/sources.csv 登記）"
            return out
        if kind not in source.allowed_kinds:
            out.message = f"來源 {source_id}（{source.tier}）不允許匯入 {kind}"
            return out
        if not path.exists():
            out.message = f"[MISSING DATA: {shown}] 檔案不存在"
            return out
        data = path.read_bytes()
        file_sha = sha256_bytes(data)
        try:
            if kind in PDF_KINDS:
                return self._import_pdf(kind, source, path, data, file_sha, out, dry_run)
            return self._import_csv(kind, source, path, data, file_sha, out, dry_run)
        except RaceDeckError as exc:
            out.status = "REJECTED"
            out.message = str(exc)
            return out

    # ---- 共用

    def _existing(self, fingerprint: str) -> dict | None:
        rows = fetch_dicts(self.con, "SELECT * FROM source_files WHERE content_fingerprint = ?", [fingerprint])
        return rows[0] if rows else None

    def _same_bytes_other_kind(self, file_sha: str, kind: str, source_id: str) -> dict | None:
        rows = fetch_dicts(
            self.con,
            "SELECT * FROM source_files WHERE file_sha256 = ? AND (kind <> ? OR source_id <> ?)",
            [file_sha, kind, source_id],
        )
        return rows[0] if rows else None

    def _archive(self, path: Path, data: bytes, file_sha: str) -> str:
        ext = path.suffix.lower() or ".bin"
        target = self.ctx.paths.archive / file_sha[:2] / f"{file_sha}{ext}"
        if target.exists():
            if sha256_bytes(target.read_bytes()) != file_sha:
                raise RaceDeckError(f"封存檔雜湊不符，已停止：{target}")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + f".tmp-{os.getpid()}")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        return self.ctx.paths.rel(target)

    def _source_file_row(self, sf_id, fingerprint, file_sha, source, kind, path, archive_rel, size, n_rows, pages):
        return {
            "source_file_id": sf_id,
            "content_fingerprint": fingerprint,
            "file_sha256": file_sha,
            "source_id": source.source_id,
            "kind": kind,
            "original_name": path.name,
            "original_path": str(path),
            "archive_path": archive_rel,
            "size_bytes": size,
            "n_rows": n_rows,
            "pdf_page_count": pages,
            "is_synthetic": source.synthetic,
            "registered_at_utc": to_db(self.ctx.now),
            "run_id": self.ctx.run_id,
        }

    def _write(self, sf_row: dict, tables: dict[str, list[dict]], aliases: list[dict]) -> None:
        con = self.con
        con.execute("BEGIN TRANSACTION")
        try:
            insert_rows(con, "source_files", [sf_row])
            for table, rows in tables.items():
                insert_rows(con, table, rows)
            if aliases:
                uniq: dict[str, dict] = {}
                for a in aliases:
                    uniq.setdefault(a["alias_key"], a)
                keys = list(uniq)
                existing = {
                    r[0]
                    for r in con.execute(
                        "SELECT alias_key FROM entity_aliases WHERE alias_key IN (SELECT unnest(?))", [keys]
                    ).fetchall()
                }
                insert_rows(con, "entity_aliases", [a for k, a in uniq.items() if k not in existing])
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise

    def _error_report(self, path: Path, fingerprint: str, errors: list[Issue]) -> str:
        d = self.ctx.paths.import_errors
        d.mkdir(parents=True, exist_ok=True)
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(["row_no", "column", "value", "error_code", "message"])
        for e in sorted(errors, key=lambda e: (e.row_no, e.column, e.code)):
            w.writerow([e.row_no, e.column, e.value or "", e.code, e.message])
        content = buf.getvalue().encode("utf-8-sig")
        base = f"{path.stem}_{fingerprint[:8]}"
        target = d / f"{base}.csv"
        n = 1
        while target.exists() and target.read_bytes() != content:
            n += 1
            target = d / f"{base}_{n}.csv"
        if not target.exists():
            target.write_bytes(content)
        return self.ctx.paths.rel(target)

    def _check_header(self, kind: str, header: list[str], errors: list[Issue]) -> None:
        spec = KINDS[kind]
        names = {c.name for c in spec}
        for c in spec:
            if c.required and c.name not in header:
                errors.append(Issue(1, c.name, None, "HEADER_MISSING", f"缺少必填欄：{c.name}"))
        for h in header:
            if h and h not in names and not (kind == "manual_decisions" and h.startswith("ctx_")):
                errors.append(Issue(1, h, None, "HEADER_UNKNOWN", f"未知欄：{h}（請核對範本，防打錯字）"))

    # ---- PDF

    def _import_pdf(self, kind, source, path, data, file_sha, out, dry_run) -> Outcome:
        if not data.startswith(b"%PDF"):
            out.message = "不是 PDF 檔"
            return out
        try:
            pages = len(PdfReader(io.BytesIO(data)).pages)
        except Exception as exc:  # noqa: BLE001 - pypdf 例外類型眾多
            out.message = f"PDF 無法讀取：{exc}"
            return out
        fingerprint = sha256_bytes(f"{kind}|{source.source_id}|{file_sha}".encode())
        existing = self._existing(fingerprint)
        if existing:
            out.status = "NOOP"
            out.source_file_id = existing["source_file_id"]
            out.message = f"相同內容已匯入為 {existing['source_file_id']}"
            return out
        other = self._same_bytes_other_kind(file_sha, kind, source.source_id)
        if other:
            out.message = f"同一檔案已以 kind={other['kind']} 來源={other['source_id']} 匯入，拒收"
            return out
        sf_id = "sf_" + fingerprint[:16]
        out.extra = {"pdf_ref": file_sha[:12], "pages": pages}
        if dry_run:
            out.status = "VALID"
            return out
        archive_rel = self._archive(path, data, file_sha)
        sf_row = self._source_file_row(sf_id, fingerprint, file_sha, source, kind, path, archive_rel, len(data), None, pages)
        self._write(sf_row, {}, [])
        out.status = "IMPORTED"
        out.source_file_id = sf_id
        return out

    # ---- CSV

    def _import_csv(self, kind, source, path, data, file_sha, out, dry_run) -> Outcome:
        header, records, issues = read_csv_bytes(data)
        fingerprint = content_fingerprint_csv(kind, source.source_id, header, records)
        existing = self._existing(fingerprint)
        if existing:
            out.status = "NOOP"
            out.source_file_id = existing["source_file_id"]
            out.message = f"相同內容已匯入為 {existing['source_file_id']}"
            return out
        other = self._same_bytes_other_kind(file_sha, kind, source.source_id)
        if other:
            out.message = f"同一檔案已以 kind={other['kind']} 來源={other['source_id']} 匯入，拒收"
            return out
        errors: list[Issue] = list(issues)
        warnings: list[Issue] = []
        self._check_header(kind, header, errors)
        if not records:
            errors.append(Issue(2, "(file)", None, "NO_ROWS", "沒有資料列"))
        sf_id = "sf_" + fingerprint[:16]
        spec = KINDS[kind]
        parsed = []
        if not any(e.code in {"HEADER_MISSING", "HEADER_DUPLICATE", "HEADER_BLANK"} for e in errors):
            for row_no, rec in records:
                parsed.append((row_no, parse_record(spec, row_no, rec, errors, source.default_tz)))
        handler = getattr(self, f"_h_{kind}")
        tables, aliases, n_dup = handler(source, sf_id, parsed, errors, warnings)
        out.n_dup_skipped = n_dup
        out.warnings = warnings
        if kind == "manual_decisions":
            out.n_blank_skipped = len(parsed) - len(tables.get("manual_decisions", []))
        if errors:
            out.errors = errors
            out.error_report = self._error_report(path, fingerprint, errors)
            return out
        out.n_rows = sum(len(v) for v in tables.values())
        if dry_run:
            out.status = "VALID"
            return out
        archive_rel = self._archive(path, data, file_sha)
        sf_row = self._source_file_row(
            sf_id, fingerprint, file_sha, source, kind, path, archive_rel, len(data), len(records), None
        )
        self._write(sf_row, tables, aliases)
        out.status = "IMPORTED"
        out.source_file_id = sf_id
        return out

    # ---- 溯源欄

    def _pdf_lookup(self, ref: str) -> dict | str:
        ref_l = ref.strip().lower()
        rows = fetch_dicts(
            self.con,
            "SELECT * FROM source_files WHERE kind IN ('hkjc_pdf','local_pdf') ORDER BY source_file_id",
        )
        hits = [r for r in rows if r["original_name"] == ref.strip()]
        if not hits and len(ref_l) >= 12:
            hits = [r for r in rows if r["file_sha256"].startswith(ref_l)]
        uniq = {r["file_sha256"]: r for r in hits}
        if not uniq:
            return f"找不到已匯入的 PDF：{ref!r}（請先以 --kind hkjc_pdf/local_pdf 匯入原件）"
        if len(uniq) > 1:
            return f"PDF 參照 {ref!r} 對應多個檔案，請改用 sha256 前綴"
        pdf = dict(next(iter(uniq.values())))
        acq = fetch_dicts(
            self.con,
            "SELECT * FROM acquisition_log WHERE file_sha256 = ? ORDER BY fetched_at_utc, acq_id",
            [pdf["file_sha256"]],
        )
        pdf["acq"] = acq_summary(acq) if acq else None
        return pdf

    def _prov(self, v: dict, row_no: int, errors: list[Issue], warnings: list[Issue], require_captured: bool) -> dict:
        pdf = None
        locs: list[str] = []
        if v.get("pdf_ref") is not None:
            res = self._pdf_lookup(v["pdf_ref"])
            if isinstance(res, str):
                errors.append(Issue(row_no, "pdf_ref", v["pdf_ref"], "PDF_REF", res))
            else:
                pdf = res
                page = v.get("pdf_page")
                if page is None:
                    errors.append(Issue(row_no, "pdf_page", None, "PDF_PAGE", "有 pdf_ref 時 pdf_page 必填"))
                elif not (1 <= page <= (pdf["pdf_page_count"] or 0)):
                    errors.append(
                        Issue(row_no, "pdf_page", str(page), "PDF_PAGE", f"頁碼超出範圍（PDF 共 {pdf['pdf_page_count']} 頁）")
                    )
                else:
                    locs.append(f"pdf:{pdf['file_sha256'][:12]}#p{page}")
        elif v.get("pdf_page") is not None:
            errors.append(Issue(row_no, "pdf_page", str(v["pdf_page"]), "PDF_PAGE", "pdf_page 需配 pdf_ref"))
        if v.get("source_locator"):
            locs.append(v["source_locator"])
        locator = "; ".join(locs) or None
        captured = v.get("captured_at")
        published = v.get("published_at")
        grade = v.get("evidence_grade")
        ref = v.get("evidence_ref")
        acq = pdf["acq"] if pdf else None
        if acq:
            if captured is not None and captured != acq["fetched_at"]:
                errors.append(
                    Issue(
                        row_no,
                        "captured_at",
                        iso_z(captured),
                        "CAPTURE_MISMATCH",
                        f"captured_at 必須等於 PDF 擷取紀錄 {iso_z(acq['fetched_at'])}（不得倒填）",
                    )
                )
            if captured is None:
                errors.append(
                    Issue(row_no, "captured_at", None, "CAPTURE_MISSING", f"請填 PDF 擷取時間 {iso_z(acq['fetched_at'])}")
                )
            if acq["published"] is not None:
                if published != acq["published"] or grade != acq["grade"]:
                    errors.append(
                        Issue(
                            row_no,
                            "published_at",
                            iso_z(published),
                            "EVIDENCE_MISMATCH",
                            f"須與 PDF 證據一致：published_at={iso_z(acq['published'])} evidence_grade={acq['grade']}",
                        )
                    )
            elif published is not None:
                errors.append(
                    Issue(row_no, "published_at", iso_z(published), "EVIDENCE_MISSING", "此 PDF 沒有可接受的公布時間證據；published_at 必須留空")
                )
        if published is not None:
            if grade is None:
                errors.append(Issue(row_no, "evidence_grade", None, "EVIDENCE_GRADE", "published_at 需要證據等級 E1–E4"))
            if not (ref or locator):
                errors.append(Issue(row_no, "evidence_ref", None, "EVIDENCE_REF", "published_at 需要 evidence_ref 或原文定位"))
        elif grade is not None:
            errors.append(Issue(row_no, "evidence_grade", grade, "EVIDENCE_GRADE", "有證據等級但沒有 published_at"))
        if require_captured and captured is None and "captured_at" not in {e.column for e in errors if e.row_no == row_no}:
            errors.append(Issue(row_no, "captured_at", None, "REQUIRED", "必填欄 captured_at 為空"))
        if captured is not None and captured > self.ctx.now:
            errors.append(Issue(row_no, "captured_at", iso_z(captured), "FUTURE", "captured_at 晚於現在"))
        if captured is not None and published is not None and captured < published:
            warnings.append(
                Issue(row_no, "captured_at", iso_z(captured), "CAPTURED_BEFORE_PUBLISHED", "captured_at 早於 published_at；以較晚者（published_at）計")
            )
        if published is not None:
            available, basis = published, "PUBLISHED"
        elif captured is not None:
            available, basis = captured, "CAPTURED"
        else:
            available, basis = None, None
        return {
            "source_locator": locator,
            "published_at_utc": to_db(published),
            "captured_at_utc": to_db(captured),
            "available_at_utc": to_db(available),
            "available_at_basis": basis,
            "evidence_grade": grade,
            "evidence_ref": ref,
        }

    def _venue(self, raw: str | None, row_no: int, column: str, errors: list[Issue]):
        if raw is None:
            return None
        code = self.cfg.venue_code_for(raw)
        if code is None:
            errors.append(
                Issue(row_no, column, raw, "VENUE_UNMAPPED", f"馬場原文 {raw!r} 未在 config/venues.csv 登記（不猜）")
            )
            return None
        return self.cfg.venues[code]

    def _horse(self, v, name_col, age, on_date, row_no, errors, suffix_col="country_suffix"):
        norm, suffix = normalize_horse(v[name_col], v.get(suffix_col))
        eff = effective_suffix(suffix, self.cfg.home_suffix)
        try:
            cohort = birth_cohort(eff, self.cfg.home_suffix, self.cfg.home_birthday, age, on_date, v.get("foaling_date"))
        except ValueError as exc:
            errors.append(Issue(row_no, "foaling_date", v.get("foaling_date"), "TYPE", str(exc)))
            cohort = None
        if not norm:
            errors.append(Issue(row_no, name_col, v[name_col], "NAME_BLANK", "正規化後馬名為空"))
        return norm, suffix, eff, cohort

    def _alias(self, entity_type, source_id, ref_kind, ref_value, raw_name, norm, suffix, cohort, sf_id, row_no, source_entity_id=None):
        return {
            "alias_key": alias_key(entity_type, source_id, ref_kind, ref_value),
            "entity_type": entity_type,
            "source_id": source_id,
            "source_entity_id": source_entity_id,
            "ref_kind": ref_kind,
            "ref_value": ref_value,
            "raw_name": raw_name,
            "norm_name": norm,
            "country_suffix": suffix,
            "birth_cohort": cohort,
            "first_source_file_id": sf_id,
            "first_row_no": row_no,
        }

    def _person_aliases(self, source_id, jockey_raw, trainer_raw, sf_id, row_no) -> list[dict]:
        out = []
        for et, raw in (("JOCKEY", jockey_raw), ("TRAINER", trainer_raw)):
            n = normalize_person(raw)
            if n:
                out.append(self._alias(et, source_id, "NAME_KEY", n, raw, n, None, None, sf_id, row_no))
        return out

    def _dedupe(self, table: str, rows: list[dict]) -> tuple[list[dict], int]:
        if not rows:
            return rows, 0
        fps = [r["row_fingerprint"] for r in rows]
        existing = {
            r[0]
            for r in self.con.execute(
                f"SELECT row_fingerprint FROM {table} WHERE row_fingerprint IN (SELECT unnest(?))", [fps]
            ).fetchall()
        }
        kept, seen, dup = [], set(), 0
        for r in rows:
            fp = r["row_fingerprint"]
            if fp in existing or fp in seen:
                dup += 1
                continue
            seen.add(fp)
            kept.append(r)
        return kept, dup

    # ---- 各 kind

    def _racecard(self, source: Source, sf_id: str, parsed, errors, warnings, hkjc: bool):
        rows = []
        for row_no, v in parsed:
            prov = self._prov(v, row_no, errors, warnings, require_captured=True)
            rows.append((row_no, v, prov))
        if not rows:
            return {}, [], 0
        uniform = {(r[2]["captured_at_utc"], r[2]["published_at_utc"], r[2]["evidence_grade"]) for r in rows}
        if len(uniform) > 1:
            errors.append(
                Issue(rows[0][0], "captured_at", None, "PROV_NOT_UNIFORM", "排位表同一檔案內所有列的 captured_at／published_at／證據等級必須一致（版本以檔案為單位）")
            )
        race_cols = (
            ["venue_raw", "post_date_hkt", "post_time_hkt", "distance_m", "local_race_no", "surface_raw", "course_raw", "class_raw", "race_name_raw"]
            if hkjc
            else ["post_time_local", "distance_m", "surface_raw", "course_raw", "class_raw", "race_name_raw"]
        )
        groups: dict[tuple, list] = {}
        for row_no, v, prov in rows:
            venue = self._venue(v.get("venue_raw"), row_no, "venue_raw", errors)
            if venue is None:
                continue
            if hkjc:
                if v["hk_meeting_date"] is None or v["hkjc_simulcast_code"] is None or v["hkjc_race_no"] is None:
                    continue
                key = (v["hk_meeting_date"], v["hkjc_simulcast_code"].upper(), v["hkjc_race_no"])
            else:
                if v["local_date"] is None or v["local_race_no"] is None:
                    continue
                key = (venue.venue_code, v["local_date"], v["local_race_no"])
            groups.setdefault(key, []).append((row_no, v, prov, venue))
        races, runners, obs, aliases = [], [], [], []
        for key, items in groups.items():
            first_row, fv, fprov, venue = items[0]
            for row_no, v, _, _ in items[1:]:
                for c in race_cols:
                    if v.get(c) != fv.get(c):
                        errors.append(
                            Issue(row_no, c, str(v.get(c)), "RACE_FIELD_INCONSISTENT", f"同一場的賽事欄必須一致（第 {first_row} 列為 {fv.get(c)!r}）")
                        )
            try:
                if hkjc:
                    if fv["post_date_hkt"] is None or fv["post_time_hkt"] is None:
                        continue
                    post_utc = local_to_utc(fv["post_date_hkt"], fv["post_time_hkt"], HK_TZ)
                    local_date = local_date_of(post_utc, venue.tz)
                    post_raw = f"{fv['post_date_hkt']:%Y-%m-%d} {fv['post_time_hkt']:%H:%M} HKT"
                    race_key_src = f"HK:{key[0]:%Y-%m-%d}:{key[1]}:R{key[2]}"
                    race_id = (
                        make_race_id(venue.host_jurisdiction, venue.venue_code, local_date, fv["local_race_no"])
                        if fv.get("local_race_no")
                        else None
                    )
                else:
                    if fv["post_time_local"] is None:
                        continue
                    local_date = fv["local_date"]
                    post_utc = local_to_utc(local_date, fv["post_time_local"], venue.tz)
                    post_raw = f"{local_date:%Y-%m-%d} {fv['post_time_local']:%H:%M} {venue.tz}"
                    race_id = make_race_id(venue.host_jurisdiction, venue.venue_code, local_date, fv["local_race_no"])
                    race_key_src = race_id
            except (TypeError, ValueError) as exc:
                errors.append(Issue(first_row, "(race)", None, "RACE_TIME", f"未能計算開跑時間：{exc}"))
                continue
            if fv.get("distance_m") is None:
                continue
            race_row_id = "rr_" + short_hash(sf_id, race_key_src, n=16)
            race_alias = None
            if hkjc:
                a = self._alias("RACE", source.source_id, "HKJC_RACE", race_key_src, race_key_src, race_key_src, None, None, sf_id, first_row)
                aliases.append(a)
                race_alias = a["alias_key"]
            races.append(
                {
                    "race_row_id": race_row_id,
                    "race_key_src": race_key_src,
                    "race_id": race_id,
                    "host_jurisdiction": venue.host_jurisdiction,
                    "venue_code": venue.venue_code,
                    "venue_raw": fv["venue_raw"],
                    "local_date": local_date,
                    "local_tz": venue.tz,
                    "local_race_no": fv.get("local_race_no"),
                    "post_time_utc": to_db(post_utc),
                    "post_time_raw": post_raw,
                    "hk_meeting_date": key[0] if hkjc else None,
                    "hkjc_simulcast_code": key[1] if hkjc else None,
                    "hkjc_race_no": key[2] if hkjc else None,
                    "distance_m": fv["distance_m"],
                    "surface_raw": fv.get("surface_raw"),
                    "course_raw": fv.get("course_raw"),
                    "class_raw": fv.get("class_raw"),
                    "race_name_raw": fv.get("race_name_raw"),
                    "alias_key": race_alias,
                    "source_file_id": sf_id,
                    "source_id": source.source_id,
                    "row_no": first_row,
                    **fprov,
                }
            )
            for row_no, v, prov, _ in items:
                if v.get("saddle_no") is None or v.get("horse_name_raw") is None or v.get("status") is None:
                    continue
                saddle = normalize_saddle(v["saddle_no"])
                norm, suffix, eff, cohort = self._horse(v, "horse_name_raw", v.get("age"), local_date, row_no, errors)
                if v.get("weight_raw") is not None and v.get("weight_unit") is None:
                    errors.append(Issue(row_no, "weight_unit", None, "REQUIRED", "有 weight_raw 時 weight_unit 必填（KG／LB）"))
                wv, wkg = parse_weight(v.get("weight_raw"), v.get("weight_unit"))
                if v.get("weight_raw") is not None and wv is None:
                    warnings.append(Issue(row_no, "weight_raw", v["weight_raw"], "WEIGHT_UNPARSED", "負磅原文未能解析成數字；保留原文"))
                ref_value = f"{race_key_src}#{saddle}"
                ha = self._alias("HORSE", source.source_id, "RUNNER_CONTEXT", ref_value, v["horse_name_raw"], norm, suffix, cohort, sf_id, row_no, v.get("source_horse_id"))
                aliases.append(ha)
                aliases.extend(self._person_aliases(source.source_id, v.get("jockey_raw"), v.get("trainer_raw"), sf_id, row_no))
                runners.append(
                    {
                        "runner_row_id": "rn_" + short_hash(sf_id, race_key_src, saddle, row_no, n=16),
                        "race_row_id": race_row_id,
                        "race_key_src": race_key_src,
                        "race_id": race_id,
                        "saddle_no_raw": v["saddle_no"],
                        "saddle_no": parse_int_loose(v["saddle_no"]),
                        "horse_name_raw": v["horse_name_raw"],
                        "horse_name_zh_raw": v.get("horse_name_zh_raw"),
                        "horse_name_norm": norm,
                        "country_suffix": suffix,
                        "age": v.get("age"),
                        "foaling_date_raw": v.get("foaling_date"),
                        "birth_cohort": cohort,
                        "sex_raw": v.get("sex_raw"),
                        "colour_raw": v.get("colour_raw"),
                        "sire_raw": v.get("sire_raw"),
                        "dam_raw": v.get("dam_raw"),
                        "draw": v.get("draw"),
                        "weight_raw": v.get("weight_raw"),
                        "weight_value": wv,
                        "weight_unit": v.get("weight_unit"),
                        "weight_kg": wkg,
                        "apprentice_claim_raw": v.get("apprentice_claim_raw"),
                        "jockey_raw": v.get("jockey_raw"),
                        "trainer_raw": v.get("trainer_raw"),
                        "jockey_norm": normalize_person(v.get("jockey_raw")),
                        "trainer_norm": normalize_person(v.get("trainer_raw")),
                        "status": v["status"],
                        "status_raw": v.get("status_raw"),
                        "source_horse_id": v.get("source_horse_id"),
                        "alias_key": ha["alias_key"],
                        "source_file_id": sf_id,
                        "source_id": source.source_id,
                        "row_no": row_no,
                        **prov,
                    }
                )
                if not hkjc and v.get("merit_rating_raw") is not None:
                    if not source.official_rating_system:
                        errors.append(
                            Issue(row_no, "merit_rating_raw", v["merit_rating_raw"], "RATING_SYSTEM", "來源未登記官方評分體系（sources.csv official_rating_system）")
                        )
                        continue
                    raw = v["merit_rating_raw"]
                    num = Decimal(raw.replace(",", ".")) if _DEC_RE.match(raw) else None
                    entity_ref = f"{race_id}#{saddle}"
                    obs.append(
                        {
                            "obs_id": "ob_" + short_hash(sf_id, row_no, "official_rating", n=16),
                            "entity_type": "RUNNER",
                            "entity_ref": entity_ref,
                            "entity_name_raw": v["horse_name_raw"],
                            "country_suffix": suffix,
                            "birth_cohort": cohort,
                            "source_horse_id": v.get("source_horse_id"),
                            "field": "official_rating",
                            "field_class": "OFFICIAL_RATING",
                            "value_raw": raw,
                            "value_num": num,
                            "value_unit": "points",
                            "rating_system": source.official_rating_system,
                            "event_at_utc": None,
                            "alias_key": None,
                            "row_fingerprint": short_hash(
                                source.source_id, "RUNNER", entity_ref, "official_rating", raw, source.official_rating_system,
                                prov["published_at_utc"], prov["evidence_grade"], prov["captured_at_utc"], n=32,
                            ),
                            "source_file_id": sf_id,
                            "source_id": source.source_id,
                            "row_no": row_no,
                            **prov,
                        }
                    )
        tables = {"races": races, "runners": runners}
        n_dup = 0
        if obs:
            obs, n_dup = self._dedupe("observations", obs)
            tables["observations"] = obs
        return tables, aliases, n_dup

    def _h_hkjc_racecard(self, source, sf_id, parsed, errors, warnings):
        return self._racecard(source, sf_id, parsed, errors, warnings, hkjc=True)

    def _h_local_racecard(self, source, sf_id, parsed, errors, warnings):
        return self._racecard(source, sf_id, parsed, errors, warnings, hkjc=False)

    def _h_past_performances(self, source, sf_id, parsed, errors, warnings):
        rows, aliases = [], []
        for row_no, v in parsed:
            prov = self._prov(v, row_no, errors, warnings, require_captured=False)
            venue = self._venue(v.get("run_venue_raw"), row_no, "run_venue_raw", errors)
            if venue is None or v.get("horse_name_raw") is None or v.get("run_local_date") is None or v.get("distance_m") is None or v.get("finish_pos_raw") is None:
                continue
            a_r, a_s = v.get("anchor_race_id"), v.get("anchor_saddle_no")
            if (a_r is None) != (a_s is None):
                errors.append(Issue(row_no, "anchor_race_id", a_r, "ANCHOR_PAIR", "anchor_race_id 與 anchor_saddle_no 須同時填或同時留空"))
                continue
            anchor = f"{a_r.strip()}#{normalize_saddle(a_s)}" if a_r else None
            norm, suffix, eff, cohort = self._horse(v, "horse_name_raw", v.get("age_at_run"), v["run_local_date"], row_no, errors)
            run_race_id = (
                make_race_id(venue.host_jurisdiction, venue.venue_code, v["run_local_date"], v["run_race_no"])
                if v.get("run_race_no")
                else None
            )
            if v.get("run_post_time_local") is not None:
                event = local_to_utc(v["run_local_date"], v["run_post_time_local"], venue.tz)
                known = True
            else:
                event = end_of_local_day(v["run_local_date"], venue.tz)
                known = False
            for col, ts in (("published_at", v.get("published_at")), ("captured_at", v.get("captured_at"))):
                if ts is None:
                    continue
                bad = ts < event if known else local_date_of(ts, venue.tz) < v["run_local_date"]
                if bad:
                    errors.append(Issue(row_no, col, iso_z(ts), "BEFORE_EVENT", f"{col} 早於該仗舉行時間（賽果不可能在賽前公布／擷取）"))
            if v.get("weight_raw") is not None and v.get("weight_unit") is None:
                errors.append(Issue(row_no, "weight_unit", None, "REQUIRED", "有 weight_raw 時 weight_unit 必填（KG／LB）"))
            wv, wkg = parse_weight(v.get("weight_raw"), v.get("weight_unit"))
            if anchor:
                a = self._alias("HORSE", source.source_id, "ANCHOR", f"{anchor}|{norm}|{eff}", v["horse_name_raw"], norm, suffix, cohort, sf_id, row_no, v.get("source_horse_id"))
            elif v.get("source_horse_id"):
                a = self._alias("HORSE", source.source_id, "SOURCE_ID", v["source_horse_id"], v["horse_name_raw"], norm, suffix, cohort, sf_id, row_no, v["source_horse_id"])
            else:
                a = self._alias("HORSE", source.source_id, "NAME_KEY", f"{norm}|{eff}|{cohort if cohort is not None else '?'}", v["horse_name_raw"], norm, suffix, cohort, sf_id, row_no)
            aliases.append(a)
            fp_fields = [
                source.source_id, anchor, norm, eff, v.get("source_horse_id"), cohort, v["run_local_date"], venue.venue_code,
                v.get("run_race_no"), v["distance_m"], v["finish_pos_raw"], v.get("field_size"), v.get("margin_raw"),
                v.get("weight_raw"), v.get("draw"), v.get("jockey_raw"), v.get("trainer_raw"), v.get("official_rating_at_run_raw"),
                v.get("race_time_raw"), v.get("sp_raw"), v.get("comment_raw"), v.get("surface_raw"), v.get("course_raw"),
                v.get("going_raw"), v.get("class_raw"), prov["published_at_utc"], prov["evidence_grade"], prov["captured_at_utc"],
            ]
            rows.append(
                {
                    "pp_row_id": "pp_" + short_hash(sf_id, row_no, n=16),
                    "anchor_runner_key": anchor,
                    "horse_name_raw": v["horse_name_raw"],
                    "horse_name_norm": norm,
                    "country_suffix": suffix,
                    "source_horse_id": v.get("source_horse_id"),
                    "foaling_date_raw": v.get("foaling_date"),
                    "age_at_run": v.get("age_at_run"),
                    "birth_cohort": cohort,
                    "run_race_id": run_race_id,
                    "run_venue_code": venue.venue_code,
                    "run_venue_raw": v["run_venue_raw"],
                    "run_local_date": v["run_local_date"],
                    "run_race_no": v.get("run_race_no"),
                    "event_at_utc": to_db(event),
                    "event_time_known": known,
                    "distance_m": v["distance_m"],
                    "surface_raw": v.get("surface_raw"),
                    "course_raw": v.get("course_raw"),
                    "going_raw": v.get("going_raw"),
                    "class_raw": v.get("class_raw"),
                    "finish_pos_raw": v["finish_pos_raw"],
                    "finish_pos": parse_int_loose(v["finish_pos_raw"]),
                    "field_size": v.get("field_size"),
                    "margin_raw": v.get("margin_raw"),
                    "weight_raw": v.get("weight_raw"),
                    "weight_value": wv,
                    "weight_unit": v.get("weight_unit"),
                    "weight_kg": wkg,
                    "draw": v.get("draw"),
                    "jockey_raw": v.get("jockey_raw"),
                    "trainer_raw": v.get("trainer_raw"),
                    "official_rating_at_run_raw": v.get("official_rating_at_run_raw"),
                    "race_time_raw": v.get("race_time_raw"),
                    "sp_raw": v.get("sp_raw"),
                    "comment_raw": v.get("comment_raw"),
                    "alias_key": a["alias_key"],
                    "row_fingerprint": short_hash(*fp_fields, n=32),
                    "source_file_id": sf_id,
                    "source_id": source.source_id,
                    "row_no": row_no,
                    **prov,
                }
            )
        rows, n_dup = self._dedupe("past_performances", rows)
        return {"past_performances": rows}, aliases, n_dup

    def _h_observations(self, source, sf_id, parsed, errors, warnings):
        rows, aliases = [], []
        for row_no, v in parsed:
            prov = self._prov(v, row_no, errors, warnings, require_captured=False)
            if v.get("entity_type") is None or v.get("field") is None or v.get("value_raw") is None:
                continue
            fd = self.cfg.fields.get(v["field"])
            if fd is None:
                errors.append(Issue(row_no, "field", v["field"], "FIELD_UNKNOWN", "欄位未在 config/fields.csv 登記"))
                continue
            et = v["entity_type"]
            if et not in fd.entity_types:
                errors.append(Issue(row_no, "entity_type", et, "ENTITY_NOT_ALLOWED", f"{fd.field} 只適用於 {'/'.join(fd.entity_types)}"))
                continue
            if source.tier not in fd.allowed_tiers:
                errors.append(
                    Issue(row_no, "field", fd.field, "TIER_NOT_ALLOWED", f"{source.tier} 來源不可寫入 {fd.field}（媒體不得寫官方值）")
                )
                continue
            if fd.requires_rating_system and not v.get("rating_system"):
                errors.append(Issue(row_no, "rating_system", None, "REQUIRED", f"{fd.field} 必須填 rating_system"))
                continue
            name_raw, suffix, cohort, a = None, None, None, None
            if et == "RUNNER":
                if v.get("race_id") is None or v.get("saddle_no") is None:
                    errors.append(Issue(row_no, "race_id", v.get("race_id"), "ENTITY_REF", "RUNNER 需要 race_id 及 saddle_no"))
                    continue
                entity_ref = f"{v['race_id'].strip()}#{normalize_saddle(v['saddle_no'])}"
                name_raw = v.get("horse_name_raw")
                if name_raw:
                    _, suffix = normalize_horse(name_raw, v.get("country_suffix"))
            elif et == "RACE":
                if v.get("race_id") is None:
                    errors.append(Issue(row_no, "race_id", None, "ENTITY_REF", "RACE 需要 race_id"))
                    continue
                entity_ref = v["race_id"].strip()
            elif et == "HORSE":
                if v.get("horse_name_raw") is None:
                    errors.append(Issue(row_no, "horse_name_raw", None, "ENTITY_REF", "HORSE 需要 horse_name_raw"))
                    continue
                norm, suffix, eff, cohort = self._horse(v, "horse_name_raw", None, None, row_no, errors)
                name_raw = v["horse_name_raw"]
                entity_ref = f"{norm}|{eff}|{cohort if cohort is not None else '?'}"
                if v.get("source_horse_id"):
                    a = self._alias("HORSE", source.source_id, "SOURCE_ID", v["source_horse_id"], name_raw, norm, suffix, cohort, sf_id, row_no, v["source_horse_id"])
                else:
                    a = self._alias("HORSE", source.source_id, "NAME_KEY", entity_ref, name_raw, norm, suffix, cohort, sf_id, row_no)
            else:
                if v.get("person_name_raw") is None:
                    errors.append(Issue(row_no, "person_name_raw", None, "ENTITY_REF", f"{et} 需要 person_name_raw"))
                    continue
                n = normalize_person(v["person_name_raw"])
                entity_ref = n or ""
                name_raw = v["person_name_raw"]
                a = self._alias(et, source.source_id, "NAME_KEY", entity_ref, name_raw, entity_ref, None, None, sf_id, row_no)
            if a:
                aliases.append(a)
            num = None
            if fd.value_kind == "NUMBER":
                raw = v["value_raw"]
                if _DEC_RE.match(raw):
                    num = Decimal(raw.replace(",", "."))
                else:
                    warnings.append(Issue(row_no, "value_raw", raw, "VALUE_NOT_NUMERIC", "數值欄未能解析；只保留原文"))
            event = v.get("event_at")
            rows.append(
                {
                    "obs_id": "ob_" + short_hash(sf_id, row_no, n=16),
                    "entity_type": et,
                    "entity_ref": entity_ref,
                    "entity_name_raw": name_raw,
                    "country_suffix": suffix,
                    "birth_cohort": cohort,
                    "source_horse_id": v.get("source_horse_id"),
                    "field": fd.field,
                    "field_class": fd.field_class,
                    "value_raw": v["value_raw"],
                    "value_num": num,
                    "value_unit": v.get("value_unit"),
                    "rating_system": v.get("rating_system"),
                    "event_at_utc": to_db(event),
                    "alias_key": a["alias_key"] if a else None,
                    "row_fingerprint": short_hash(
                        source.source_id, et, entity_ref, fd.field, v["value_raw"], v.get("value_unit"), v.get("rating_system"),
                        to_db(event), prov["published_at_utc"], prov["evidence_grade"], prov["captured_at_utc"], n=32,
                    ),
                    "source_file_id": sf_id,
                    "source_id": source.source_id,
                    "row_no": row_no,
                    **prov,
                }
            )
        rows, n_dup = self._dedupe("observations", rows)
        return {"observations": rows}, aliases, n_dup

    def _h_connection_stats(self, source, sf_id, parsed, errors, warnings):
        rows, aliases = [], []
        for row_no, v in parsed:
            prov = self._prov(v, row_no, errors, warnings, require_captured=False)
            st = v.get("subject_type")
            if st is None or v.get("definition_key") is None or v.get("starts") is None or v.get("wins") is None:
                continue
            need_j = st in ("JOCKEY", "JOCKEY_TRAINER")
            need_t = st in ("TRAINER", "JOCKEY_TRAINER")
            if need_j and not v.get("jockey_name_raw"):
                errors.append(Issue(row_no, "jockey_name_raw", None, "REQUIRED", f"{st} 需要 jockey_name_raw"))
            if need_t and not v.get("trainer_name_raw"):
                errors.append(Issue(row_no, "trainer_name_raw", None, "REQUIRED", f"{st} 需要 trainer_name_raw"))
            ps, pe = v.get("period_start"), v.get("period_end")
            if (ps is None) != (pe is None):
                errors.append(Issue(row_no, "period_start", None, "PERIOD", "period_start 與 period_end 須同時填"))
            if ps and pe and ps > pe:
                errors.append(Issue(row_no, "period_start", str(ps), "PERIOD", "period_start 晚於 period_end"))
            if not v.get("period_label_raw") and not (ps and pe):
                errors.append(Issue(row_no, "period_label_raw", None, "PERIOD", "必須保留觀察期：填 period_label_raw 或 period_start＋period_end"))
            if v["starts"] < 0 or v["wins"] < 0 or (v.get("places") is not None and v["places"] < 0):
                errors.append(Issue(row_no, "starts", str(v["starts"]), "NEGATIVE", "出賽／勝出／位置數不可為負"))
            if v["wins"] > v["starts"]:
                errors.append(Issue(row_no, "wins", str(v["wins"]), "WINS_GT_STARTS", "勝出數大於出賽數"))
            jn = normalize_person(v.get("jockey_name_raw")) if need_j else None
            tn = normalize_person(v.get("trainer_name_raw")) if need_t else None
            ja = self._alias("JOCKEY", source.source_id, "NAME_KEY", jn, v["jockey_name_raw"], jn, None, None, sf_id, row_no) if jn else None
            ta = self._alias("TRAINER", source.source_id, "NAME_KEY", tn, v["trainer_name_raw"], tn, None, None, sf_id, row_no) if tn else None
            aliases.extend([x for x in (ja, ta) if x])
            event = end_of_local_day(pe, source.default_tz) if pe else None
            rows.append(
                {
                    "stat_id": "st_" + short_hash(sf_id, row_no, n=16),
                    "subject_type": st,
                    "jockey_name_raw": v.get("jockey_name_raw") if need_j else None,
                    "trainer_name_raw": v.get("trainer_name_raw") if need_t else None,
                    "jockey_norm": jn,
                    "trainer_norm": tn,
                    "definition_key": v["definition_key"],
                    "period_label_raw": v.get("period_label_raw"),
                    "period_start": ps,
                    "period_end": pe,
                    "scope_raw": v.get("scope_raw"),
                    "starts": v["starts"],
                    "wins": v["wins"],
                    "places": v.get("places"),
                    "win_pct_raw": v.get("win_pct_raw"),
                    "event_at_utc": to_db(event),
                    "jockey_alias_key": ja["alias_key"] if ja else None,
                    "trainer_alias_key": ta["alias_key"] if ta else None,
                    "row_fingerprint": short_hash(
                        source.source_id, st, jn, tn, v["definition_key"], v.get("period_label_raw"), ps, pe, v.get("scope_raw"),
                        v["starts"], v["wins"], v.get("places"), v.get("win_pct_raw"), prov["published_at_utc"],
                        prov["evidence_grade"], prov["captured_at_utc"], n=32,
                    ),
                    "source_file_id": sf_id,
                    "source_id": source.source_id,
                    "row_no": row_no,
                    **prov,
                }
            )
        rows, n_dup = self._dedupe("connection_stats", rows)
        return {"connection_stats": rows}, aliases, n_dup

    def _h_target_results(self, source, sf_id, parsed, errors, warnings):
        from racedeck.identity import target_race_post_times

        targets = target_race_post_times(self.con, self.cfg)
        rows = []
        for row_no, v in parsed:
            prov = self._prov(v, row_no, errors, warnings, require_captured=True)
            if v.get("race_id") is None or v.get("saddle_no") is None:
                continue
            rid = v["race_id"].strip()
            if rid not in targets:
                errors.append(
                    Issue(row_no, "race_id", rid, "NOT_TARGET_RACE", "不是已知目標場次；歷史賽果請用 --kind past_performances")
                )
                continue
            post = targets[rid]
            cap = v.get("captured_at")
            pub = v.get("published_at")
            for col, ts in (("published_at", pub), ("captured_at", cap)):
                if ts is not None and ts < as_utc(post):
                    errors.append(Issue(row_no, col, iso_z(ts), "BEFORE_EVENT", f"{col} 早於該場開跑"))
            rows.append(
                {
                    "result_row_id": "rs_" + short_hash(sf_id, row_no, n=16),
                    "race_id": rid,
                    "saddle_no_raw": v["saddle_no"],
                    "saddle_no": parse_int_loose(v["saddle_no"]),
                    "horse_name_raw": v["horse_name_raw"],
                    "finish_pos_raw": v["finish_pos_raw"],
                    "finish_pos": parse_int_loose(v["finish_pos_raw"]),
                    "margin_raw": v.get("margin_raw"),
                    "race_time_raw": v.get("race_time_raw"),
                    "sp_raw": v.get("sp_raw"),
                    "event_at_utc": post,
                    "source_file_id": sf_id,
                    "source_id": source.source_id,
                    "row_no": row_no,
                    **prov,
                }
            )
        return {"race_results": rows}, [], 0

    def _h_manual_decisions(self, source, sf_id, parsed, errors, warnings):
        rows = []
        for row_no, v in parsed:
            dt = v.get("decision_type")
            if dt is None:
                continue
            for c in ("target_key", "reviewer", "reviewed_at"):
                if v.get(c) is None:
                    errors.append(Issue(row_no, c, None, "REQUIRED", f"{dt} 需要 {c}"))
            if dt == "ALIAS_CONFIRM" and not v.get("internal_id"):
                errors.append(Issue(row_no, "internal_id", None, "REQUIRED", "ALIAS_CONFIRM 需要 internal_id"))
            if dt == "CONFLICT_ACCEPT_SOURCE":
                cs = v.get("chosen_source_id")
                if not cs:
                    errors.append(Issue(row_no, "chosen_source_id", None, "REQUIRED", "CONFLICT_ACCEPT_SOURCE 需要 chosen_source_id"))
                elif cs not in self.cfg.sources:
                    errors.append(Issue(row_no, "chosen_source_id", cs, "SOURCE_UNKNOWN", "未知來源"))
            if v.get("reviewed_at") is not None and v["reviewed_at"] > self.ctx.now:
                errors.append(Issue(row_no, "reviewed_at", iso_z(v["reviewed_at"]), "FUTURE", "reviewed_at 晚於現在"))
            rows.append(
                {
                    "decision_id": "D_" + short_hash(sf_id, row_no),
                    "decision_type": dt,
                    "target_key": v.get("target_key"),
                    "internal_id": v.get("internal_id"),
                    "chosen_source_id": v.get("chosen_source_id"),
                    "reviewer": v.get("reviewer"),
                    "reviewed_at_utc": to_db(v.get("reviewed_at")),
                    "note": v.get("note"),
                    "source_file_id": sf_id,
                    "row_no": row_no,
                }
            )
        if not rows and not errors:
            errors.append(Issue(2, "decision_type", None, "NO_DECISIONS", "全部列都未填 decision_type，沒有可匯入的決議"))
        return {"manual_decisions": rows}, [], 0

    def _h_acquisition_log(self, source, sf_id, parsed, errors, warnings):
        rows = []
        for row_no, v in parsed:
            sha = (v.get("file_sha256") or "").lower()
            if sha and not _SHA256_RE.match(sha):
                errors.append(Issue(row_no, "file_sha256", v.get("file_sha256"), "SHA256", "須為 64 位小寫十六進位"))
            b32 = v.get("file_sha1_b32")
            if b32 and not _B32_RE.match(b32):
                errors.append(Issue(row_no, "file_sha1_b32", b32, "SHA1_B32", "須為 32 位 base32"))
            url = v.get("url")
            if url and "result" in url.casefold():
                errors.append(Issue(row_no, "url", url, "URL_RESULTS_FORBIDDEN", "網址含 result／results，一律不收（防賽果污染）"))
            if v.get("method") == "HTTP_GET" and (not url or v.get("http_status") is None):
                errors.append(Issue(row_no, "url", url, "REQUIRED", "HTTP_GET 需要 url 及 http_status"))
            fetched = v.get("fetched_at")
            if fetched is not None and fetched > self.ctx.now:
                errors.append(Issue(row_no, "fetched_at", iso_z(fetched), "FUTURE", "fetched_at 晚於現在（不得倒填或預填）"))
            cands: list[tuple[datetime, str, str]] = []
            lm = None
            if v.get("last_modified_raw"):
                try:
                    lm = parse_http_date(v["last_modified_raw"])
                    cands.append((lm, "E2", f"E2 Last-Modified {v['last_modified_raw']}"))
                except TimeParseError as exc:
                    errors.append(Issue(row_no, "last_modified_raw", v["last_modified_raw"], "TYPE", str(exc)))
            wb = None
            if v.get("wayback_timestamp"):
                try:
                    wb = parse_wayback_ts(v["wayback_timestamp"])
                except TimeParseError as exc:
                    errors.append(Issue(row_no, "wayback_timestamp", v["wayback_timestamp"], "TYPE", str(exc)))
                if wb is not None:
                    if v.get("wayback_digest") and b32 and v["wayback_digest"].upper() == b32:
                        cands.append((wb, "E1", f"E1 web.archive.org {v['wayback_timestamp']} digest {v['wayback_digest']}"))
                    else:
                        warnings.append(
                            Issue(row_no, "wayback_digest", v.get("wayback_digest"), "WAYBACK_DIGEST_MISMATCH", "存檔摘要與檔案不符或缺；不計 E1")
                        )
            pr = v.get("printed_issue_time")
            if pr is not None:
                if not v.get("printed_issue_locator"):
                    errors.append(Issue(row_no, "printed_issue_locator", None, "REQUIRED", "E3 需要印明時間的定位（頁碼）"))
                else:
                    cands.append((pr, "E3", f"E3 文件印明 {iso_z(pr)} @ {v['printed_issue_locator']}"))
            ur = v.get("user_record_time")
            if ur is not None:
                if not v.get("user_record_ref"):
                    errors.append(Issue(row_no, "user_record_ref", None, "REQUIRED", "E4 需要紀錄出處"))
                else:
                    cands.append((ur, "E4", f"E4 取得紀錄 {iso_z(ur)} @ {v['user_record_ref']}"))
            if fetched is not None:
                for t, g, _ in cands:
                    if g in ("E3", "E4") and t > fetched:
                        errors.append(Issue(row_no, "fetched_at", iso_z(fetched), "EVIDENCE_AFTER_FETCH", f"{g} 時間晚於擷取時間，不合理"))
            cands.sort()
            published, grade = (cands[0][0], cands[0][1]) if cands else (None, "NONE")
            rows.append(
                {
                    "acq_id": "acq_" + short_hash(sf_id, row_no, n=16),
                    "source_file_id": sf_id,
                    "row_no": row_no,
                    "file_name": v.get("file_name"),
                    "file_sha256": sha,
                    "file_sha1_b32": b32,
                    "method": v.get("method"),
                    "url": url,
                    "fetched_at_utc": to_db(fetched),
                    "http_status": v.get("http_status"),
                    "last_modified_raw": v.get("last_modified_raw"),
                    "last_modified_utc": to_db(lm),
                    "etag": v.get("etag"),
                    "content_type": v.get("content_type"),
                    "content_length": v.get("content_length"),
                    "wayback_timestamp_utc": to_db(wb),
                    "wayback_digest": v.get("wayback_digest"),
                    "wayback_url": v.get("wayback_url"),
                    "printed_issue_time_utc": to_db(pr),
                    "printed_issue_locator": v.get("printed_issue_locator"),
                    "user_record_time_utc": to_db(ur),
                    "user_record_ref": v.get("user_record_ref"),
                    "published_at_utc": to_db(published),
                    "evidence_grade": grade,
                    "evidence_ref": "; ".join(c[2] for c in cands) or None,
                    "notes": v.get("notes"),
                }
            )
        return {"acquisition_log": rows}, [], 0


def acq_summary(rows: list[dict]) -> dict:
    """同一檔案多個擷取紀錄：擷取時間取最早；公布時間取全部證據最早者。"""
    fetched = min(as_utc(r["fetched_at_utc"]) for r in rows)
    with_pub = [r for r in rows if r["published_at_utc"] is not None]
    if with_pub:
        best = min(with_pub, key=lambda r: (r["published_at_utc"], r["acq_id"]))
        return {
            "fetched_at": fetched,
            "published": as_utc(best["published_at_utc"]),
            "grade": best["evidence_grade"],
            "ref": best["evidence_ref"],
        }
    return {"fetched_at": fetched, "published": None, "grade": None, "ref": None}


def file_digests(path: Path) -> tuple[str, str]:
    data = Path(path).read_bytes()
    return sha256_bytes(data), sha1_b32_bytes(data)
