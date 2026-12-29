# south-africa-horse-racing-data-deck｜racedeck

海外賽馬賽前研究庫（南非馬 Flat MVP）。本地、可重跑、可按截止時間重建的賽前資料庫：

- **HKJC 官方排位表**：目標場次及全馬名單底稿（PDF 原件封存＋頁碼引用；第一版以人工整理的 CSV 入庫）。
- **南非本地官方資料**：核對本地場次、官方欄位及歷史賽果。
- **外部媒體**：只補充往績、評分、騎練統計及觀點；不覆寫官方原始值。

首版只做資料整理及初步研究；不做投注策略、模型訓練或排名。臨場場地、即時賠率、退出／換人監控、賽後覆盤、能力／勝出／投注三套排序及 Core 2／Coverage 4／Reserve 2 保留為**未啟用**下游模組（`src/racedeck/downstream.py`）。

## 安裝

需要 Python 3.11 或以上。建議先開虛擬環境：

```bash
python -m pip install -e ".[dev]"
```

依賴版本已鎖定：duckdb 1.5.6、tzdata 2026.6（Windows 時區資料）、pypdf 6.21.4（只數 PDF 頁數）、pytest 9.2.0。

## 四個子命令

```bash
racedeck [--root 資料根] [--config config目錄] [--db 資料庫] import|validate|snapshot|report ...
```

| 子命令 | 用途 | 主要參數 |
|---|---|---|
| `import` | 匯入 CSV／PDF；相同內容重複匯入為 no-op | `--kind --source 檔案…` 或 `--batch 計劃.csv`；`--dry-run` |
| `validate` | 核對衝突、配對、可用時間；輸出覆核清單及逐匹核對；或核對快照完整性 | `--as-of`、`--meeting`、`--snapshot` |
| `snapshot` | 按截止時間建快照；關鍵衝突時只出診斷包；截止前未能證明的場次會以 `NOTICE` 列出，以 `--race` 指定則 BLOCKED | `--meeting --as-of`、`--race`（可重複） |
| `report` | 由快照產生研究包（runners.csv、research.md、quality.md、manifest.json） | `--snapshot` |

Exit code：`0` 成功或 no-op｜`1` 輸入／用法錯誤｜`2` 有關鍵衝突（validate 發現或 snapshot 被阻）｜`3` 不可變／完整性違規。

## 示範（SYNTHETIC 資料）

`examples/synthetic/` 全部是合成資料，只作示範及程式測試。

```bash
python -m racedeck --root demo import --batch examples/synthetic/import_plan_v1.csv
```

```bash
python -m racedeck --root demo validate
```

```bash
python -m racedeck --root demo snapshot --meeting ZA-SYN-20261017 --as-of 2026-10-17T09:00:00+08:00
```

```bash
python -m racedeck --root demo report --snapshot <snapshot_id>
```

```bash
python -m racedeck --root demo validate --snapshot <snapshot_id>
```

關鍵衝突示範（途程不符＋同馬號不同馬名 → `status=BLOCKED exit=2`，只寫 `out/diagnostics/`）：

```bash
python -m racedeck --root demo_conflict import --batch examples/synthetic/import_plan_conflict.csv
```

```bash
python -m racedeck --root demo_conflict snapshot --meeting ZA-SYN-20261017 --as-of 2026-10-17T09:00:00+08:00
```

## 真實賽事工作流程

1. **取得來源**：只下載核准清單內的網址（`tools/fetch_approved.py`，不跟連結或轉址、拒絕含 result 的網址），或由你上傳原件。每個檔案記錄實際擷取時間（UTC）、HTTP 標頭、SHA-256 及（如有）web.archive.org 截止前存檔，輸出 `acquisition_log` CSV。**擷取時間不得倒填。**
2. **匯入擷取紀錄及 PDF 原件**：`--kind acquisition_log`，然後 `--kind hkjc_pdf`／`local_pdf`。
3. **人工整理 CSV**（`templates/`）：每列記錄 `pdf_ref`＋`pdf_page`；`captured_at` 必須等於該 PDF 的擷取時間；`published_at` 只可填有證據的時間，並填 `evidence_grade`。
4. **匯入**：`hkjc_racecard`、`local_racecard`、`past_performances`、`observations`、`connection_stats`。
5. **validate**：看 `validation.md`、`reconciliation.csv`（逐匹核對 HKJC／本地官方的馬名、馬號、出賽狀態）及 `review_queue.csv`。覆核後在 `review_queue.csv` 填 `decision_type` 等欄，以 `--kind manual_decisions` 匯入。
6. **snapshot**：`--as-of` 必須帶時區偏移，而且必須早於開跑；否則停止，不會自行改時間。
7. **report**，再用 `validate --snapshot` 核對完整性。

### 截止時間及證據規則

- `available_at` ＝ 有證據的 `published_at`，否則 `captured_at`；兩者皆缺 → 不入快照。
- 證據等級：E1 web.archive.org 截止前存檔（摘要與檔案相同）｜E2 官方伺服器 Last-Modified｜E3 文件印明的發出時間（附頁碼）｜E4 你截止前取得原件的可核實紀錄。檔案修改時間、口頭說明、媒體報道日期都不算。
- 只有日期的公布時間 → 來源時區當日 23:59:59。
- 往績必須早於該場開跑，且不屬本次目標場次；快照程式不讀 `race_results`（目標場次賽果）。
- 快照 ID 含輸入雜湊、程式指紋、設定雜湊及截止時間；同一 ID 內容不同即拒絕（exit 3）。新版本只會產生新快照，舊快照檔案設為唯讀、永不改寫。

### Excel 存檔注意

- 另存為「**CSV UTF-8（逗號分隔）**」；非 UTF-8 一律拒收。
- 日期時間欄請先設為「文字」格式，輸入 `2026-11-28T21:00:00+08:00` 這類帶偏移的值；日期用 `YYYY-MM-DD`，時間用 `HH:MM`。
- 表頭須與範本一致（欄序不限，不可有未知欄）；空格即 NULL，報告顯示「未知」，不會以 0 或平均補齊。

## 目錄

```text
config/            設定及參考表（sources、venues、fields、stat_definitions、settings.toml）
templates/         匯入範本（UTF-8 BOM，只有表頭）
src/racedeck/      程式（只增不改；不含網絡存取）
tools/             核准清單下載器、資料字典產生器
examples/synthetic SYNTHETIC 示範資料
tests/             T1–T7、守衛、單元及端到端測試
docs/              資料字典
data/  out/        執行時產生（不入版本庫）
```

## 測試

```bash
python -m pytest -q
```

```bash
python -m pytest -v -m "t1 or t2 or t3 or t4 or t5 or t6 or t7"
```

資料字典見 `docs/DATA_DICTIONARY.md`（由 `python tools/gen_data_dictionary.py` 產生）。
