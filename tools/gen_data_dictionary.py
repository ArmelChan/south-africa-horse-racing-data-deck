"""由 DDL、匯入範本規格、快照表規格及衝突目錄產生 docs/DATA_DICTIONARY.md（確保文件與程式一致）。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from racedeck.conflicts import CATALOG  # noqa: E402
from racedeck.schemas import KINDS  # noqa: E402
from racedeck.snapshot import SNAP_TABLES  # noqa: E402

TABLE_DESC = {
    "schema_migrations": "schema 版本；升級既有庫前自動備份到 data/db/backups/。",
    "run_log": "每次執行指令一列（包括 no-op 及失敗）；牆鐘時間只在此表，不入任何內容雜湊。",
    "source_files": "原檔登記；content_fingerprint（kind＋來源＋解析後儲存格）已存在＝重複匯入 → no-op。",
    "acquisition_log": "擷取紀錄：網址、實際擷取時間、HTTP 標頭、雜湊、存檔證據；按規則算出 published_at 及證據等級（E1–E4／NONE）。",
    "races": "每個來源檔版本、每場一列；race_id 為本地身份（HKJC 未印本地場次號時為 NULL，按時間＋途程對位）。",
    "runners": "每個來源檔版本、每匹一列；出賽狀態按版本保存；horse_id 不寫回本表（按 as_of 配對，見 alias_resolutions 及快照）。",
    "entity_aliases": "來源指涉實體的每種方式（首次出現時登記）。",
    "alias_resolutions": "每次 validate／snapshot 計算的配對狀態（內部 ID、狀態、方法、候選、採用的人工決議）。",
    "manual_decisions": "人工覆核記錄：ALIAS_CONFIRM／ALIAS_REJECT／CONFLICT_ACCEPT_SOURCE；同一目標取最新，同時間兩個決議 → DECISION_CONFLICT。",
    "past_performances": "歷史往績（官方或媒體）；row_fingerprint 跨檔去重；published_at 不得早於該仗。目標場次賽果不入此表。",
    "observations": "評分、賠率、觀點等觀測；field_class 決定報告分欄；不換算、不合成。",
    "connection_stats": "騎練統計；必須保留觀察期、出賽數、勝出數；口徑未登記即 UNCONFIRMED；MVP 不加總。",
    "race_results": "目標場次賽果（賽後）；快照程式不讀此表。",
    "conflicts": "每次 validate／snapshot 的衝突；conflict_id 只由代碼、範圍、欄位、兩邊值及來源組成，值不變則 ID 不變。",
    "snapshots": "快照登記（只插入）。",
}

COL_DESC = {
    "available_at_utc": "有證據的 published_at，否則 captured_at；NULL＝不入快照",
    "available_at_basis": "PUBLISHED／CAPTURED",
    "evidence_grade": "E1 存檔｜E2 Last-Modified｜E3 文件印明｜E4 截止前取得紀錄",
    "captured_at_utc": "實際擷取時間（不得倒填）",
    "published_at_utc": "有證據的公布時間",
    "source_locator": "原文定位，例如 pdf:<sha256前12位>#p<頁碼>",
    "row_no": "原檔列號（Excel 列號；第一條資料＝2）",
    "race_key_src": "來源原生鍵：HKJC=HK:港日:代號:R場次；本地＝race_id",
    "birth_cohort": "出生季：本地馬按 8 月 1 日規則；外國馬只用提供的出生年份",
    "weight_kg": "只作物理單位換算（LB×0.45359237）供比對；原值另存",
    "status": "RUNNER／SCRATCHED／RESERVE（必填，不推測）",
    "content_fingerprint": "kind＋來源＋解析後儲存格的 SHA-256（不受 BOM、CRLF、引號影響）",
    "row_fingerprint": "內容去重鍵",
    "alias_key": "A_＋雜湊（實體類型、來源、指涉方式、指涉值）",
    "field_class": "OFFICIAL_RATING／COMMERCIAL_RATING／ODDS／OPINION／OTHER",
    "value_num": "只作數字解析；不換算",
    "rating_system": "評分體系；ODDS 類為賠率類型",
    "blocks_freeze": "CRITICAL 而未解決",
    "match_status": "CONFIRMED_STRUCTURAL／CONFIRMED_KEY／CONFIRMED_SOURCE_ID／CONFIRMED_MANUAL／PROPOSED／AMBIGUOUS／UNMATCHED／REJECTED",
    "input_hash": "構成快照內容的來源檔及決議檔指紋（排序）之 SHA-256",
    "content_hash": "規範化列序列 SHA-256（不依賴 Parquet 位元組）",
    "code_fingerprint": "原始碼（LF 正規化）＋ DuckDB 版本＋ Python 主次版本",
}


def parse_ddl(sql: str) -> list[tuple[str, list[tuple[str, str, bool]]]]:
    out = []
    for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", sql, re.S):
        cols = []
        for line in m.group(2).splitlines():
            line = line.strip().rstrip(",")
            if not line or line.startswith("--") or line.upper().startswith("PRIMARY KEY"):
                continue
            parts = line.split()
            name, typ = parts[0], parts[1]
            cols.append((name, typ, "NOT NULL" not in line.upper() and "PRIMARY KEY" not in line.upper()))
        out.append((m.group(1), cols))
    return out


def main() -> None:
    sql = (REPO / "src/racedeck/sql/001_init.sql").read_text(encoding="utf-8")
    L = ["# 資料字典（由 tools/gen_data_dictionary.py 產生）", ""]
    L += [
        "## 共用約定", "",
        "- 時間：庫內一律 TIMESTAMP（UTC、不帶時區），欄名 *_utc；輸入時間戳必須帶偏移；只有日期的公布時間以來源時區當日 23:59:59 計。",
        "- 缺值：儲存格去空白後為空 → NULL；不以 0、平均或推測補；報告顯示「未知」。",
        "- 原值：來源欄位以 *_raw 保存；唯一換算是負磅 lb→kg（只供比對）。評分、賠率不換算、不合成。",
        "- 只增不改：全部表只 INSERT；更正以新版本或人工決議表示。",
        "- 編碼：輸入 UTF-8（有無 BOM 皆可）；輸出 CSV＝UTF-8 BOM＋CRLF；MD／JSON＝UTF-8＋LF。",
        "- ID 全部由內容計算：source_file_id＝sf_＋內容指紋前 16 位；race_id＝主辦地-馬場-當地日期-R場次；runner_key＝race_id#馬號；"
        "horse_id＝H_＋雜湊（正規化馬名、後綴、出生季；算不到出生季則以 race_id 為範圍）；snapshot_id＝賽日__asof時間__雜湊。",
        "",
        "## 資料庫表（DuckDB）", "",
    ]
    for table, cols in parse_ddl(sql):
        L += [f"### {table}", "", TABLE_DESC.get(table, ""), "", "| 欄 | 型別 | 可 NULL | 說明 |", "|---|---|---|---|"]
        for name, typ, nullable in cols:
            L.append(f"| {name} | {typ} | {'✓' if nullable else ''} | {COL_DESC.get(name, '')} |")
        L.append("")
    L += ["## 匯入範本（templates/*.csv）", "", "**粗體＝必填**；`pdf_ref` 有值時 `pdf_page` 必填；`published_at` 有值時必須有 `evidence_grade` 及出處。", ""]
    for kind, cols in KINDS.items():
        L.append(f"### {kind}")
        L.append("")
        L.append("| 欄 | 型別 | 必填 | 說明 |")
        L.append("|---|---|---|---|")
        for c in cols:
            typ = c.ctype + (f"（{'/'.join(c.enum)}）" if c.enum else "")
            L.append(f"| {'**' + c.name + '**' if c.required else c.name} | {typ} | {'是' if c.required else ''} | {c.desc} |")
        L.append("")
    L += ["## 快照檔案（data/snapshots/<id>/ 或 out/diagnostics/<id>/）", ""]
    for name, (cols, keys) in SNAP_TABLES.items():
        L.append(f"### {name}.parquet（排序鍵：{', '.join(keys)}）")
        L.append("")
        L.append(", ".join(f"`{c}` {t}" for c, t in cols))
        L.append("")
    L += ["## 衝突代碼", "", "| 代碼 | 類別 | 嚴重度 | 可用決議 |", "|---|---|---|---|"]
    for code, (cat, sev, res) in CATALOG.items():
        L.append(f"| {code} | {cat} | {sev} | {'／'.join(res) or '修正資料'} |")
    L.append("")
    L.append("凍結閘門：沒有未解決的 CRITICAL → FROZEN（寫 data/snapshots/）；否則 BLOCKED（只寫 out/diagnostics/，exit 2）。")
    L.append("")
    (REPO / "docs").mkdir(exist_ok=True)
    (REPO / "docs/DATA_DICTIONARY.md").write_text("\n".join(L), encoding="utf-8", newline="\n")
    print("docs/DATA_DICTIONARY.md written")


if __name__ == "__main__":
    main()
