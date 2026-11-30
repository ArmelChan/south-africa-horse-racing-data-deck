# 資料字典（由 tools/gen_data_dictionary.py 產生）

## 共用約定

- 時間：庫內一律 TIMESTAMP（UTC、不帶時區），欄名 *_utc；輸入時間戳必須帶偏移；只有日期的公布時間以來源時區當日 23:59:59 計。
- 缺值：儲存格去空白後為空 → NULL；不以 0、平均或推測補；報告顯示「未知」。
- 原值：來源欄位以 *_raw 保存；唯一換算是負磅 lb→kg（只供比對）。評分、賠率不換算、不合成。
- 只增不改：全部表只 INSERT；更正以新版本或人工決議表示。
- 編碼：輸入 UTF-8（有無 BOM 皆可）；輸出 CSV＝UTF-8 BOM＋CRLF；MD／JSON＝UTF-8＋LF。
- ID 全部由內容計算：source_file_id＝sf_＋內容指紋前 16 位；race_id＝主辦地-馬場-當地日期-R場次；runner_key＝race_id#馬號；horse_id＝H_＋雜湊（正規化馬名、後綴、出生季；算不到出生季則以 race_id 為範圍）；snapshot_id＝賽日__asof時間__雜湊。

## 資料庫表（DuckDB）

### schema_migrations

schema 版本；升級既有庫前自動備份到 data/db/backups/。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| version | INTEGER |  |  |
| applied_at_utc | TIMESTAMP |  |  |
| sql_sha256 | VARCHAR |  |  |

### run_log

每次執行指令一列（包括 no-op 及失敗）；牆鐘時間只在此表，不入任何內容雜湊。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| run_id | VARCHAR |  |  |
| command | VARCHAR |  |  |
| args_json | VARCHAR |  |  |
| started_at_utc | TIMESTAMP |  |  |
| finished_at_utc | TIMESTAMP |  |  |
| outcome | VARCHAR |  |  |
| exit_code | INTEGER |  |  |
| code_version | VARCHAR |  |  |
| code_fingerprint | VARCHAR |  | 原始碼（LF 正規化）＋ DuckDB 版本＋ Python 主次版本 |
| detail_json | VARCHAR | ✓ |  |

### source_files

原檔登記；content_fingerprint（kind＋來源＋解析後儲存格）已存在＝重複匯入 → no-op。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| source_file_id | VARCHAR |  |  |
| content_fingerprint | VARCHAR |  | kind＋來源＋解析後儲存格的 SHA-256（不受 BOM、CRLF、引號影響） |
| file_sha256 | VARCHAR |  |  |
| source_id | VARCHAR |  |  |
| kind | VARCHAR |  |  |
| original_name | VARCHAR |  |  |
| original_path | VARCHAR |  |  |
| archive_path | VARCHAR |  |  |
| size_bytes | BIGINT |  |  |
| n_rows | INTEGER | ✓ |  |
| pdf_page_count | INTEGER | ✓ |  |
| is_synthetic | BOOLEAN |  |  |
| registered_at_utc | TIMESTAMP |  |  |
| run_id | VARCHAR |  |  |

### acquisition_log

擷取紀錄：網址、實際擷取時間、HTTP 標頭、雜湊、存檔證據；按規則算出 published_at 及證據等級（E1–E4／NONE）。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| acq_id | VARCHAR |  |  |
| source_file_id | VARCHAR |  |  |
| row_no | INTEGER |  | 原檔列號（Excel 列號；第一條資料＝2） |
| file_name | VARCHAR |  |  |
| file_sha256 | VARCHAR |  |  |
| file_sha1_b32 | VARCHAR | ✓ |  |
| method | VARCHAR |  |  |
| url | VARCHAR | ✓ |  |
| fetched_at_utc | TIMESTAMP |  |  |
| http_status | INTEGER | ✓ |  |
| last_modified_raw | VARCHAR | ✓ |  |
| last_modified_utc | TIMESTAMP | ✓ |  |
| etag | VARCHAR | ✓ |  |
| content_type | VARCHAR | ✓ |  |
| content_length | BIGINT | ✓ |  |
| wayback_timestamp_utc | TIMESTAMP | ✓ |  |
| wayback_digest | VARCHAR | ✓ |  |
| wayback_url | VARCHAR | ✓ |  |
| printed_issue_time_utc | TIMESTAMP | ✓ |  |
| printed_issue_locator | VARCHAR | ✓ |  |
| user_record_time_utc | TIMESTAMP | ✓ |  |
| user_record_ref | VARCHAR | ✓ |  |
| published_at_utc | TIMESTAMP | ✓ | 有證據的公布時間 |
| evidence_grade | VARCHAR |  | E1 存檔｜E2 Last-Modified｜E3 文件印明｜E4 截止前取得紀錄 |
| evidence_ref | VARCHAR | ✓ |  |
| notes | VARCHAR | ✓ |  |

### races

每個來源檔版本、每場一列；race_id 為本地身份（HKJC 未印本地場次號時為 NULL，按時間＋途程對位）。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| race_row_id | VARCHAR |  |  |
| race_key_src | VARCHAR |  | 來源原生鍵：HKJC=HK:港日:代號:R場次；本地＝race_id |
| race_id | VARCHAR | ✓ |  |
| host_jurisdiction | VARCHAR |  |  |
| venue_code | VARCHAR |  |  |
| venue_raw | VARCHAR |  |  |
| local_date | DATE |  |  |
| local_tz | VARCHAR |  |  |
| local_race_no | INTEGER | ✓ |  |
| post_time_utc | TIMESTAMP |  |  |
| post_time_raw | VARCHAR |  |  |
| hk_meeting_date | DATE | ✓ |  |
| hkjc_simulcast_code | VARCHAR | ✓ |  |
| hkjc_race_no | INTEGER | ✓ |  |
| distance_m | INTEGER |  |  |
| surface_raw | VARCHAR | ✓ |  |
| course_raw | VARCHAR | ✓ |  |
| class_raw | VARCHAR | ✓ |  |
| race_name_raw | VARCHAR | ✓ |  |
| alias_key | VARCHAR | ✓ | A_＋雜湊（實體類型、來源、指涉方式、指涉值） |
| source_file_id | VARCHAR |  |  |
| source_id | VARCHAR |  |  |
| row_no | INTEGER |  | 原檔列號（Excel 列號；第一條資料＝2） |
| source_locator | VARCHAR | ✓ | 原文定位，例如 pdf:<sha256前12位>#p<頁碼> |
| published_at_utc | TIMESTAMP | ✓ | 有證據的公布時間 |
| captured_at_utc | TIMESTAMP | ✓ | 實際擷取時間（不得倒填） |
| available_at_utc | TIMESTAMP | ✓ | 有證據的 published_at，否則 captured_at；NULL＝不入快照 |
| available_at_basis | VARCHAR | ✓ | PUBLISHED／CAPTURED |
| evidence_grade | VARCHAR | ✓ | E1 存檔｜E2 Last-Modified｜E3 文件印明｜E4 截止前取得紀錄 |
| evidence_ref | VARCHAR | ✓ |  |

### runners

每個來源檔版本、每匹一列；出賽狀態按版本保存；horse_id 不寫回本表（按 as_of 配對，見 alias_resolutions 及快照）。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| runner_row_id | VARCHAR |  |  |
| race_row_id | VARCHAR |  |  |
| race_key_src | VARCHAR |  | 來源原生鍵：HKJC=HK:港日:代號:R場次；本地＝race_id |
| race_id | VARCHAR | ✓ |  |
| saddle_no_raw | VARCHAR |  |  |
| saddle_no | INTEGER | ✓ |  |
| horse_name_raw | VARCHAR |  |  |
| horse_name_zh_raw | VARCHAR | ✓ |  |
| horse_name_norm | VARCHAR |  |  |
| country_suffix | VARCHAR | ✓ |  |
| age | INTEGER | ✓ |  |
| foaling_date_raw | VARCHAR | ✓ |  |
| birth_cohort | INTEGER | ✓ | 出生季：本地馬按 8 月 1 日規則；外國馬只用提供的出生年份 |
| sex_raw | VARCHAR | ✓ |  |
| colour_raw | VARCHAR | ✓ |  |
| sire_raw | VARCHAR | ✓ |  |
| dam_raw | VARCHAR | ✓ |  |
| draw | INTEGER | ✓ |  |
| weight_raw | VARCHAR | ✓ |  |
| weight_value | DECIMAL(6,2) | ✓ |  |
| weight_unit | VARCHAR | ✓ |  |
| weight_kg | DECIMAL(6,2) | ✓ | 只作物理單位換算（LB×0.45359237）供比對；原值另存 |
| apprentice_claim_raw | VARCHAR | ✓ |  |
| jockey_raw | VARCHAR | ✓ |  |
| trainer_raw | VARCHAR | ✓ |  |
| jockey_norm | VARCHAR | ✓ |  |
| trainer_norm | VARCHAR | ✓ |  |
| status | VARCHAR |  | RUNNER／SCRATCHED／RESERVE（必填，不推測） |
| status_raw | VARCHAR | ✓ |  |
| source_horse_id | VARCHAR | ✓ |  |
| alias_key | VARCHAR |  | A_＋雜湊（實體類型、來源、指涉方式、指涉值） |
| source_file_id | VARCHAR |  |  |
| source_id | VARCHAR |  |  |
| row_no | INTEGER |  | 原檔列號（Excel 列號；第一條資料＝2） |
| source_locator | VARCHAR | ✓ | 原文定位，例如 pdf:<sha256前12位>#p<頁碼> |
| published_at_utc | TIMESTAMP | ✓ | 有證據的公布時間 |
| captured_at_utc | TIMESTAMP | ✓ | 實際擷取時間（不得倒填） |
| available_at_utc | TIMESTAMP | ✓ | 有證據的 published_at，否則 captured_at；NULL＝不入快照 |
| available_at_basis | VARCHAR | ✓ | PUBLISHED／CAPTURED |
| evidence_grade | VARCHAR | ✓ | E1 存檔｜E2 Last-Modified｜E3 文件印明｜E4 截止前取得紀錄 |
| evidence_ref | VARCHAR | ✓ |  |

### entity_aliases

來源指涉實體的每種方式（首次出現時登記）。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| alias_key | VARCHAR |  | A_＋雜湊（實體類型、來源、指涉方式、指涉值） |
| entity_type | VARCHAR |  |  |
| source_id | VARCHAR |  |  |
| source_entity_id | VARCHAR | ✓ |  |
| ref_kind | VARCHAR |  |  |
| ref_value | VARCHAR |  |  |
| raw_name | VARCHAR |  |  |
| norm_name | VARCHAR |  |  |
| country_suffix | VARCHAR | ✓ |  |
| birth_cohort | INTEGER | ✓ | 出生季：本地馬按 8 月 1 日規則；外國馬只用提供的出生年份 |
| first_source_file_id | VARCHAR |  |  |
| first_row_no | INTEGER |  |  |

### alias_resolutions

每次 validate／snapshot 計算的配對狀態（內部 ID、狀態、方法、候選、採用的人工決議）。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| run_id | VARCHAR |  |  |
| as_of_utc | TIMESTAMP | ✓ |  |
| alias_key | VARCHAR |  | A_＋雜湊（實體類型、來源、指涉方式、指涉值） |
| internal_id | VARCHAR | ✓ |  |
| match_status | VARCHAR |  | CONFIRMED_STRUCTURAL／CONFIRMED_KEY／CONFIRMED_SOURCE_ID／CONFIRMED_MANUAL／PROPOSED／AMBIGUOUS／UNMATCHED／REJECTED |
| match_method | VARCHAR | ✓ |  |
| candidate_ids | VARCHAR | ✓ |  |
| decision_id | VARCHAR | ✓ |  |

### manual_decisions

人工覆核記錄：ALIAS_CONFIRM／ALIAS_REJECT／CONFLICT_ACCEPT_SOURCE；同一目標取最新，同時間兩個決議 → DECISION_CONFLICT。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| decision_id | VARCHAR |  |  |
| decision_type | VARCHAR |  |  |
| target_key | VARCHAR |  |  |
| internal_id | VARCHAR | ✓ |  |
| chosen_source_id | VARCHAR | ✓ |  |
| reviewer | VARCHAR |  |  |
| reviewed_at_utc | TIMESTAMP |  |  |
| note | VARCHAR | ✓ |  |
| source_file_id | VARCHAR |  |  |
| row_no | INTEGER |  | 原檔列號（Excel 列號；第一條資料＝2） |

### past_performances

歷史往績（官方或媒體）；row_fingerprint 跨檔去重；published_at 不得早於該仗。目標場次賽果不入此表。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| pp_row_id | VARCHAR |  |  |
| anchor_runner_key | VARCHAR | ✓ |  |
| horse_name_raw | VARCHAR |  |  |
| horse_name_norm | VARCHAR |  |  |
| country_suffix | VARCHAR | ✓ |  |
| source_horse_id | VARCHAR | ✓ |  |
| foaling_date_raw | VARCHAR | ✓ |  |
| age_at_run | INTEGER | ✓ |  |
| birth_cohort | INTEGER | ✓ | 出生季：本地馬按 8 月 1 日規則；外國馬只用提供的出生年份 |
| run_race_id | VARCHAR | ✓ |  |
| run_venue_code | VARCHAR |  |  |
| run_venue_raw | VARCHAR |  |  |
| run_local_date | DATE |  |  |
| run_race_no | INTEGER | ✓ |  |
| event_at_utc | TIMESTAMP |  |  |
| event_time_known | BOOLEAN |  |  |
| distance_m | INTEGER |  |  |
| surface_raw | VARCHAR | ✓ |  |
| course_raw | VARCHAR | ✓ |  |
| going_raw | VARCHAR | ✓ |  |
| class_raw | VARCHAR | ✓ |  |
| finish_pos_raw | VARCHAR |  |  |
| finish_pos | INTEGER | ✓ |  |
| field_size | INTEGER | ✓ |  |
| margin_raw | VARCHAR | ✓ |  |
| weight_raw | VARCHAR | ✓ |  |
| weight_value | DECIMAL(6,2) | ✓ |  |
| weight_unit | VARCHAR | ✓ |  |
| weight_kg | DECIMAL(6,2) | ✓ | 只作物理單位換算（LB×0.45359237）供比對；原值另存 |
| draw | INTEGER | ✓ |  |
| jockey_raw | VARCHAR | ✓ |  |
| trainer_raw | VARCHAR | ✓ |  |
| official_rating_at_run_raw | VARCHAR | ✓ |  |
| race_time_raw | VARCHAR | ✓ |  |
| sp_raw | VARCHAR | ✓ |  |
| comment_raw | VARCHAR | ✓ |  |
| alias_key | VARCHAR |  | A_＋雜湊（實體類型、來源、指涉方式、指涉值） |
| row_fingerprint | VARCHAR |  | 內容去重鍵 |
| source_file_id | VARCHAR |  |  |
| source_id | VARCHAR |  |  |
| row_no | INTEGER |  | 原檔列號（Excel 列號；第一條資料＝2） |
| source_locator | VARCHAR | ✓ | 原文定位，例如 pdf:<sha256前12位>#p<頁碼> |
| published_at_utc | TIMESTAMP | ✓ | 有證據的公布時間 |
| captured_at_utc | TIMESTAMP | ✓ | 實際擷取時間（不得倒填） |
| available_at_utc | TIMESTAMP | ✓ | 有證據的 published_at，否則 captured_at；NULL＝不入快照 |
| available_at_basis | VARCHAR | ✓ | PUBLISHED／CAPTURED |
| evidence_grade | VARCHAR | ✓ | E1 存檔｜E2 Last-Modified｜E3 文件印明｜E4 截止前取得紀錄 |
| evidence_ref | VARCHAR | ✓ |  |

### observations

評分、賠率、觀點等觀測；field_class 決定報告分欄；不換算、不合成。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| obs_id | VARCHAR |  |  |
| entity_type | VARCHAR |  |  |
| entity_ref | VARCHAR |  |  |
| entity_name_raw | VARCHAR | ✓ |  |
| country_suffix | VARCHAR | ✓ |  |
| birth_cohort | INTEGER | ✓ | 出生季：本地馬按 8 月 1 日規則；外國馬只用提供的出生年份 |
| source_horse_id | VARCHAR | ✓ |  |
| field | VARCHAR |  |  |
| field_class | VARCHAR |  | OFFICIAL_RATING／COMMERCIAL_RATING／ODDS／OPINION／OTHER |
| value_raw | VARCHAR |  |  |
| value_num | DECIMAL(18,4) | ✓ | 只作數字解析；不換算 |
| value_unit | VARCHAR | ✓ |  |
| rating_system | VARCHAR | ✓ | 評分體系；ODDS 類為賠率類型 |
| event_at_utc | TIMESTAMP | ✓ |  |
| alias_key | VARCHAR | ✓ | A_＋雜湊（實體類型、來源、指涉方式、指涉值） |
| row_fingerprint | VARCHAR |  | 內容去重鍵 |
| source_file_id | VARCHAR |  |  |
| source_id | VARCHAR |  |  |
| row_no | INTEGER |  | 原檔列號（Excel 列號；第一條資料＝2） |
| source_locator | VARCHAR | ✓ | 原文定位，例如 pdf:<sha256前12位>#p<頁碼> |
| published_at_utc | TIMESTAMP | ✓ | 有證據的公布時間 |
| captured_at_utc | TIMESTAMP | ✓ | 實際擷取時間（不得倒填） |
| available_at_utc | TIMESTAMP | ✓ | 有證據的 published_at，否則 captured_at；NULL＝不入快照 |
| available_at_basis | VARCHAR | ✓ | PUBLISHED／CAPTURED |
| evidence_grade | VARCHAR | ✓ | E1 存檔｜E2 Last-Modified｜E3 文件印明｜E4 截止前取得紀錄 |
| evidence_ref | VARCHAR | ✓ |  |

### connection_stats

騎練統計；必須保留觀察期、出賽數、勝出數；口徑未登記即 UNCONFIRMED；MVP 不加總。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| stat_id | VARCHAR |  |  |
| subject_type | VARCHAR |  |  |
| jockey_name_raw | VARCHAR | ✓ |  |
| trainer_name_raw | VARCHAR | ✓ |  |
| jockey_norm | VARCHAR | ✓ |  |
| trainer_norm | VARCHAR | ✓ |  |
| definition_key | VARCHAR |  |  |
| period_label_raw | VARCHAR | ✓ |  |
| period_start | DATE | ✓ |  |
| period_end | DATE | ✓ |  |
| scope_raw | VARCHAR | ✓ |  |
| starts | INTEGER |  |  |
| wins | INTEGER |  |  |
| places | INTEGER | ✓ |  |
| win_pct_raw | VARCHAR | ✓ |  |
| event_at_utc | TIMESTAMP | ✓ |  |
| jockey_alias_key | VARCHAR | ✓ |  |
| trainer_alias_key | VARCHAR | ✓ |  |
| row_fingerprint | VARCHAR |  | 內容去重鍵 |
| source_file_id | VARCHAR |  |  |
| source_id | VARCHAR |  |  |
| row_no | INTEGER |  | 原檔列號（Excel 列號；第一條資料＝2） |
| source_locator | VARCHAR | ✓ | 原文定位，例如 pdf:<sha256前12位>#p<頁碼> |
| published_at_utc | TIMESTAMP | ✓ | 有證據的公布時間 |
| captured_at_utc | TIMESTAMP | ✓ | 實際擷取時間（不得倒填） |
| available_at_utc | TIMESTAMP | ✓ | 有證據的 published_at，否則 captured_at；NULL＝不入快照 |
| available_at_basis | VARCHAR | ✓ | PUBLISHED／CAPTURED |
| evidence_grade | VARCHAR | ✓ | E1 存檔｜E2 Last-Modified｜E3 文件印明｜E4 截止前取得紀錄 |
| evidence_ref | VARCHAR | ✓ |  |

### race_results

目標場次賽果（賽後）；快照程式不讀此表。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| result_row_id | VARCHAR |  |  |
| race_id | VARCHAR |  |  |
| saddle_no_raw | VARCHAR |  |  |
| saddle_no | INTEGER | ✓ |  |
| horse_name_raw | VARCHAR |  |  |
| finish_pos_raw | VARCHAR |  |  |
| finish_pos | INTEGER | ✓ |  |
| margin_raw | VARCHAR | ✓ |  |
| race_time_raw | VARCHAR | ✓ |  |
| sp_raw | VARCHAR | ✓ |  |
| event_at_utc | TIMESTAMP |  |  |
| source_file_id | VARCHAR |  |  |
| source_id | VARCHAR |  |  |
| row_no | INTEGER |  | 原檔列號（Excel 列號；第一條資料＝2） |
| source_locator | VARCHAR | ✓ | 原文定位，例如 pdf:<sha256前12位>#p<頁碼> |
| published_at_utc | TIMESTAMP | ✓ | 有證據的公布時間 |
| captured_at_utc | TIMESTAMP | ✓ | 實際擷取時間（不得倒填） |
| available_at_utc | TIMESTAMP | ✓ | 有證據的 published_at，否則 captured_at；NULL＝不入快照 |
| available_at_basis | VARCHAR | ✓ | PUBLISHED／CAPTURED |
| evidence_grade | VARCHAR | ✓ | E1 存檔｜E2 Last-Modified｜E3 文件印明｜E4 截止前取得紀錄 |
| evidence_ref | VARCHAR | ✓ |  |

### conflicts

每次 validate／snapshot 的衝突；conflict_id 只由代碼、範圍、欄位、兩邊值及來源組成，值不變則 ID 不變。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| run_id | VARCHAR |  |  |
| as_of_utc | TIMESTAMP | ✓ |  |
| conflict_id | VARCHAR |  |  |
| code | VARCHAR |  |  |
| category | VARCHAR |  |  |
| severity | VARCHAR |  |  |
| race_id | VARCHAR | ✓ |  |
| entity_key | VARCHAR | ✓ |  |
| field | VARCHAR | ✓ |  |
| value_a | VARCHAR | ✓ |  |
| value_b | VARCHAR | ✓ |  |
| ref_a | VARCHAR | ✓ |  |
| ref_b | VARCHAR | ✓ |  |
| resolved_by | VARCHAR | ✓ |  |
| blocks_freeze | BOOLEAN |  | CRITICAL 而未解決 |
| message | VARCHAR | ✓ |  |

### snapshots

快照登記（只插入）。

| 欄 | 型別 | 可 NULL | 說明 |
|---|---|---|---|
| snapshot_id | VARCHAR |  |  |
| meeting_key | VARCHAR |  |  |
| race_ids | VARCHAR |  |  |
| as_of_utc | TIMESTAMP |  |  |
| min_post_time_utc | TIMESTAMP | ✓ |  |
| status | VARCHAR |  | RUNNER／SCRATCHED／RESERVE（必填，不推測） |
| input_hash | VARCHAR |  | 構成快照內容的來源檔及決議檔指紋（排序）之 SHA-256 |
| code_version | VARCHAR |  |  |
| code_fingerprint | VARCHAR |  | 原始碼（LF 正規化）＋ DuckDB 版本＋ Python 主次版本 |
| params_hash | VARCHAR |  |  |
| schema_version | INTEGER |  |  |
| content_hash | VARCHAR |  | 規範化列序列 SHA-256（不依賴 Parquet 位元組） |
| path | VARCHAR |  |  |
| n_runners | INTEGER |  |  |
| n_pp | INTEGER |  |  |
| n_obs | INTEGER |  |  |
| n_stats | INTEGER |  |  |
| n_critical | INTEGER |  |  |
| n_warning | INTEGER |  |  |
| is_synthetic | BOOLEAN |  |  |
| run_id | VARCHAR |  |  |

## 匯入範本（templates/*.csv）

**粗體＝必填**；`pdf_ref` 有值時 `pdf_page` 必填；`published_at` 有值時必須有 `evidence_grade` 及出處。

### hkjc_racecard

| 欄 | 型別 | 必填 | 說明 |
|---|---|---|---|
| **pdf_ref** | str | 是 | HKJC PDF 原檔名或 sha256 前綴 |
| **pdf_page** | int | 是 |  |
| **hk_meeting_date** | date | 是 |  |
| **hkjc_simulcast_code** | str | 是 | HKJC 轉播場次代號，例如 S2 |
| **hkjc_race_no** | int | 是 |  |
| **venue_raw** | str | 是 |  |
| **post_date_hkt** | date | 是 | 開跑的香港日曆日期 |
| **post_time_hkt** | hhmm | 是 |  |
| **distance_m** | int | 是 |  |
| **saddle_no** | str | 是 |  |
| **horse_name_raw** | str | 是 |  |
| **status** | enum（RUNNER/SCRATCHED/RESERVE） | 是 |  |
| local_race_no | int |  | PDF 有印本地場次號才填 |
| surface_raw | str |  |  |
| course_raw | str |  |  |
| class_raw | str |  |  |
| race_name_raw | str |  |  |
| horse_name_zh_raw | str |  |  |
| country_suffix | str |  |  |
| age | int |  |  |
| foaling_date | str |  |  |
| sex_raw | str |  |  |
| draw | int |  |  |
| weight_raw | str |  |  |
| weight_unit | enum（KG/LB） |  |  |
| jockey_raw | str |  |  |
| trainer_raw | str |  |  |
| status_raw | str |  |  |
| source_locator | str |  | 原文定位（頁碼、表格、段落、網址） |
| published_at | dt_or_date |  | 來源公布時間；必須附證據等級及出處 |
| **captured_at** | dt | 是 | 實際擷取時間（不得倒填） |
| evidence_grade | enum（E1/E2/E3/E4） |  | published_at 的證據等級 E1–E4 |
| evidence_ref | str |  | 證據出處 |

### local_racecard

| 欄 | 型別 | 必填 | 說明 |
|---|---|---|---|
| **venue_raw** | str | 是 |  |
| **local_date** | date | 是 |  |
| **local_race_no** | int | 是 |  |
| **post_time_local** | hhmm | 是 |  |
| **distance_m** | int | 是 |  |
| **saddle_no** | str | 是 |  |
| **horse_name_raw** | str | 是 |  |
| **status** | enum（RUNNER/SCRATCHED/RESERVE） | 是 |  |
| surface_raw | str |  |  |
| course_raw | str |  |  |
| class_raw | str |  |  |
| race_name_raw | str |  |  |
| country_suffix | str |  |  |
| age | int |  |  |
| foaling_date | str |  |  |
| sex_raw | str |  |  |
| colour_raw | str |  |  |
| sire_raw | str |  |  |
| dam_raw | str |  |  |
| draw | int |  |  |
| weight_raw | str |  |  |
| weight_unit | enum（KG/LB） |  |  |
| apprentice_claim_raw | str |  |  |
| jockey_raw | str |  |  |
| trainer_raw | str |  |  |
| merit_rating_raw | str |  | 官方評分原文（寫入 observations.official_rating） |
| status_raw | str |  |  |
| source_horse_id | str |  |  |
| pdf_ref | str |  | 已匯入 PDF 的原檔名或 12 位以上 sha256 前綴 |
| pdf_page | int |  | PDF 頁碼（1 起） |
| source_locator | str |  | 原文定位（頁碼、表格、段落、網址） |
| published_at | dt_or_date |  | 來源公布時間；必須附證據等級及出處 |
| **captured_at** | dt | 是 | 實際擷取時間（不得倒填） |
| evidence_grade | enum（E1/E2/E3/E4） |  | published_at 的證據等級 E1–E4 |
| evidence_ref | str |  | 證據出處 |

### past_performances

| 欄 | 型別 | 必填 | 說明 |
|---|---|---|---|
| **horse_name_raw** | str | 是 |  |
| **run_venue_raw** | str | 是 |  |
| **run_local_date** | date | 是 |  |
| **distance_m** | int | 是 |  |
| **finish_pos_raw** | str | 是 |  |
| anchor_race_id | str |  | 錨點：目標 race_id（與 anchor_saddle_no 成對） |
| anchor_saddle_no | str |  |  |
| source_horse_id | str |  |  |
| country_suffix | str |  |  |
| foaling_date | str |  |  |
| age_at_run | int |  |  |
| run_race_no | int |  |  |
| run_post_time_local | hhmm |  |  |
| surface_raw | str |  |  |
| course_raw | str |  |  |
| going_raw | str |  |  |
| class_raw | str |  |  |
| field_size | int |  |  |
| margin_raw | str |  |  |
| weight_raw | str |  |  |
| weight_unit | enum（KG/LB） |  |  |
| draw | int |  |  |
| jockey_raw | str |  |  |
| trainer_raw | str |  |  |
| official_rating_at_run_raw | str |  |  |
| race_time_raw | str |  |  |
| sp_raw | str |  |  |
| comment_raw | str |  |  |
| pdf_ref | str |  | 已匯入 PDF 的原檔名或 12 位以上 sha256 前綴 |
| pdf_page | int |  | PDF 頁碼（1 起） |
| source_locator | str |  | 原文定位（頁碼、表格、段落、網址） |
| published_at | dt_or_date |  | 來源公布時間；必須附證據等級及出處 |
| captured_at | dt |  | 實際擷取時間（不得倒填） |
| evidence_grade | enum（E1/E2/E3/E4） |  | published_at 的證據等級 E1–E4 |
| evidence_ref | str |  | 證據出處 |

### observations

| 欄 | 型別 | 必填 | 說明 |
|---|---|---|---|
| **entity_type** | enum（RUNNER/HORSE/JOCKEY/TRAINER/RACE） | 是 |  |
| **field** | str | 是 |  |
| **value_raw** | str | 是 |  |
| race_id | str |  |  |
| saddle_no | str |  |  |
| horse_name_raw | str |  |  |
| person_name_raw | str |  |  |
| country_suffix | str |  |  |
| foaling_date | str |  |  |
| source_horse_id | str |  |  |
| value_unit | str |  |  |
| rating_system | str |  |  |
| event_at | dt_or_date |  |  |
| pdf_ref | str |  | 已匯入 PDF 的原檔名或 12 位以上 sha256 前綴 |
| pdf_page | int |  | PDF 頁碼（1 起） |
| source_locator | str |  | 原文定位（頁碼、表格、段落、網址） |
| published_at | dt_or_date |  | 來源公布時間；必須附證據等級及出處 |
| captured_at | dt |  | 實際擷取時間（不得倒填） |
| evidence_grade | enum（E1/E2/E3/E4） |  | published_at 的證據等級 E1–E4 |
| evidence_ref | str |  | 證據出處 |

### connection_stats

| 欄 | 型別 | 必填 | 說明 |
|---|---|---|---|
| **subject_type** | enum（JOCKEY/TRAINER/JOCKEY_TRAINER） | 是 |  |
| **definition_key** | str | 是 |  |
| **starts** | int | 是 |  |
| **wins** | int | 是 |  |
| jockey_name_raw | str |  |  |
| trainer_name_raw | str |  |  |
| period_label_raw | str |  |  |
| period_start | date |  |  |
| period_end | date |  |  |
| places | int |  |  |
| win_pct_raw | str |  |  |
| scope_raw | str |  |  |
| pdf_ref | str |  | 已匯入 PDF 的原檔名或 12 位以上 sha256 前綴 |
| pdf_page | int |  | PDF 頁碼（1 起） |
| source_locator | str |  | 原文定位（頁碼、表格、段落、網址） |
| published_at | dt_or_date |  | 來源公布時間；必須附證據等級及出處 |
| captured_at | dt |  | 實際擷取時間（不得倒填） |
| evidence_grade | enum（E1/E2/E3/E4） |  | published_at 的證據等級 E1–E4 |
| evidence_ref | str |  | 證據出處 |

### target_results

| 欄 | 型別 | 必填 | 說明 |
|---|---|---|---|
| **race_id** | str | 是 |  |
| **saddle_no** | str | 是 |  |
| **horse_name_raw** | str | 是 |  |
| **finish_pos_raw** | str | 是 |  |
| margin_raw | str |  |  |
| race_time_raw | str |  |  |
| sp_raw | str |  |  |
| source_locator | str |  | 原文定位（頁碼、表格、段落、網址） |
| published_at | dt_or_date |  | 來源公布時間；必須附證據等級及出處 |
| **captured_at** | dt | 是 | 實際擷取時間（不得倒填） |
| evidence_grade | enum（E1/E2/E3/E4） |  | published_at 的證據等級 E1–E4 |
| evidence_ref | str |  | 證據出處 |

### manual_decisions

| 欄 | 型別 | 必填 | 說明 |
|---|---|---|---|
| decision_type | enum（ALIAS_CONFIRM/ALIAS_REJECT/CONFLICT_ACCEPT_SOURCE） |  | 空白＝未處理，略過 |
| target_key | str |  | alias_key 或 conflict_id |
| internal_id | str |  | ALIAS_CONFIRM 必填 |
| chosen_source_id | str |  | CONFLICT_ACCEPT_SOURCE 必填 |
| reviewer | str |  |  |
| reviewed_at | dt |  |  |
| note | str |  |  |

### acquisition_log

| 欄 | 型別 | 必填 | 說明 |
|---|---|---|---|
| **file_name** | str | 是 | 存檔檔名 |
| **file_sha256** | str | 是 |  |
| **method** | enum（HTTP_GET/UPLOAD） | 是 |  |
| **fetched_at** | dt | 是 | 實際擷取時間（下載完成或首次見到上傳檔） |
| file_sha1_b32 | str |  | Wayback digest 比對用 |
| url | str |  |  |
| http_status | int |  |  |
| last_modified_raw | str |  |  |
| etag | str |  |  |
| content_type | str |  |  |
| content_length | int |  |  |
| wayback_timestamp | str |  | 14 位數字 YYYYMMDDhhmmss |
| wayback_digest | str |  |  |
| wayback_url | str |  |  |
| printed_issue_time | dt |  | E3：文件印明的發出時間 |
| printed_issue_locator | str |  |  |
| user_record_time | dt |  | E4：截止前取得原件的可核實紀錄時間 |
| user_record_ref | str |  |  |
| notes | str |  |  |

### import_plan

| 欄 | 型別 | 必填 | 說明 |
|---|---|---|---|
| **kind** | str | 是 |  |
| **source_id** | str | 是 |  |
| **path** | str | 是 | 相對於計劃檔 |

## 快照檔案（data/snapshots/<id>/ 或 out/diagnostics/<id>/）

### races.parquet（排序鍵：race_ref）

`race_ref` VARCHAR, `race_id` VARCHAR, `meeting_key` VARCHAR, `host_jurisdiction` VARCHAR, `venue_code` VARCHAR, `venue_name` VARCHAR, `local_tz` VARCHAR, `local_date` DATE, `local_race_no` INTEGER, `hk_meeting_date` DATE, `hkjc_simulcast_code` VARCHAR, `hkjc_race_no` INTEGER, `post_time_utc` TIMESTAMP, `post_time_local` VARCHAR, `post_time_hkt` VARCHAR, `post_time_source` VARCHAR, `min_post_time_utc` TIMESTAMP, `post_time_hkjc_utc` TIMESTAMP, `post_time_local_official_utc` TIMESTAMP, `distance_m` INTEGER, `distance_source` VARCHAR, `distance_hkjc` INTEGER, `distance_local` INTEGER, `surface_raw_local` VARCHAR, `surface_raw_hkjc` VARCHAR, `course_raw_local` VARCHAR, `course_raw_hkjc` VARCHAR, `class_raw_local` VARCHAR, `class_raw_hkjc` VARCHAR, `race_name_local` VARCHAR, `race_name_hkjc` VARCHAR, `identity_status` VARCHAR, `map_method` VARCHAR, `hkjc_source_file_id` VARCHAR, `hkjc_source_locator` VARCHAR, `hkjc_available_at_utc` TIMESTAMP, `local_source_file_id` VARCHAR, `local_source_locator` VARCHAR, `local_available_at_utc` TIMESTAMP

### runners.parquet（排序鍵：race_ref, runner_key, pairing）

`race_ref` VARCHAR, `race_id` VARCHAR, `runner_key` VARCHAR, `pairing` VARCHAR, `saddle_hkjc` VARCHAR, `saddle_local` VARCHAR, `saddle_display` VARCHAR, `horse_id` VARCHAR, `identity_scope` VARCHAR, `birth_cohort` INTEGER, `eff_suffix` VARCHAR, `horse_name_hkjc` VARCHAR, `horse_name_local` VARCHAR, `horse_name_zh` VARCHAR, `horse_name_norm` VARCHAR, `status_hkjc` VARCHAR, `status_local` VARCHAR, `status_resolved` VARCHAR, `status_source` VARCHAR, `draw_hkjc` INTEGER, `draw_local` INTEGER, `weight_hkjc_raw` VARCHAR, `weight_hkjc_unit` VARCHAR, `weight_hkjc_kg` DECIMAL(6,2), `weight_local_raw` VARCHAR, `weight_local_unit` VARCHAR, `weight_local_kg` DECIMAL(6,2), `jockey_hkjc` VARCHAR, `jockey_local` VARCHAR, `trainer_hkjc` VARCHAR, `trainer_local` VARCHAR, `jockey_id` VARCHAR, `trainer_id` VARCHAR, `age_hkjc` INTEGER, `age_local` INTEGER, `sex_raw` VARCHAR, `colour_raw` VARCHAR, `sire_raw` VARCHAR, `dam_raw` VARCHAR, `apprentice_claim_raw` VARCHAR, `hkjc_runner_row_id` VARCHAR, `local_runner_row_id` VARCHAR, `hkjc_source_locator` VARCHAR, `local_source_locator` VARCHAR, `hkjc_available_at_utc` TIMESTAMP, `local_available_at_utc` TIMESTAMP

### past_performances.parquet（排序鍵：runner_key, pp_row_id）

`runner_key` VARCHAR, `horse_id` VARCHAR, `pp_row_id` VARCHAR, `link_method` VARCHAR, `pp_seq` INTEGER, `is_primary` BOOLEAN, `source_tier` VARCHAR, `horse_name_raw` VARCHAR, `run_local_date` DATE, `run_venue_code` VARCHAR, `run_venue_raw` VARCHAR, `run_race_no` INTEGER, `run_race_id` VARCHAR, `event_at_utc` TIMESTAMP, `event_time_known` BOOLEAN, `distance_m` INTEGER, `surface_raw` VARCHAR, `course_raw` VARCHAR, `going_raw` VARCHAR, `class_raw` VARCHAR, `finish_pos_raw` VARCHAR, `finish_pos` INTEGER, `field_size` INTEGER, `margin_raw` VARCHAR, `weight_raw` VARCHAR, `weight_unit` VARCHAR, `weight_kg` DECIMAL(6,2), `draw` INTEGER, `jockey_raw` VARCHAR, `trainer_raw` VARCHAR, `official_rating_at_run_raw` VARCHAR, `race_time_raw` VARCHAR, `sp_raw` VARCHAR, `comment_raw` VARCHAR, `source_id` VARCHAR, `source_file_id` VARCHAR, `row_no` INTEGER, `source_locator` VARCHAR, `published_at_utc` TIMESTAMP, `captured_at_utc` TIMESTAMP, `available_at_utc` TIMESTAMP, `available_at_basis` VARCHAR, `evidence_grade` VARCHAR, `evidence_ref` VARCHAR

### observations.parquet（排序鍵：entity_key, obs_id）

`entity_key` VARCHAR, `entity_type` VARCHAR, `obs_id` VARCHAR, `link_method` VARCHAR, `field` VARCHAR, `field_class` VARCHAR, `value_raw` VARCHAR, `value_num` DECIMAL(18,4), `value_unit` VARCHAR, `rating_system` VARCHAR, `event_at_utc` TIMESTAMP, `is_latest` BOOLEAN, `source_tier` VARCHAR, `entity_name_raw` VARCHAR, `source_id` VARCHAR, `source_file_id` VARCHAR, `row_no` INTEGER, `source_locator` VARCHAR, `published_at_utc` TIMESTAMP, `captured_at_utc` TIMESTAMP, `available_at_utc` TIMESTAMP, `available_at_basis` VARCHAR, `evidence_grade` VARCHAR, `evidence_ref` VARCHAR

### connection_stats.parquet（排序鍵：stat_id）

`stat_id` VARCHAR, `subject_type` VARCHAR, `jockey_id` VARCHAR, `trainer_id` VARCHAR, `jockey_name_raw` VARCHAR, `trainer_name_raw` VARCHAR, `definition_key` VARCHAR, `definition_status` VARCHAR, `period_label_raw` VARCHAR, `period_start` DATE, `period_end` DATE, `scope_raw` VARCHAR, `starts` INTEGER, `wins` INTEGER, `places` INTEGER, `win_pct_raw` VARCHAR, `event_at_utc` TIMESTAMP, `source_id` VARCHAR, `source_file_id` VARCHAR, `row_no` INTEGER, `source_locator` VARCHAR, `published_at_utc` TIMESTAMP, `captured_at_utc` TIMESTAMP, `available_at_utc` TIMESTAMP, `available_at_basis` VARCHAR, `evidence_grade` VARCHAR, `evidence_ref` VARCHAR

### aliases.parquet（排序鍵：alias_key）

`alias_key` VARCHAR, `entity_type` VARCHAR, `source_id` VARCHAR, `ref_kind` VARCHAR, `ref_value` VARCHAR, `raw_name` VARCHAR, `internal_id` VARCHAR, `match_status` VARCHAR, `match_method` VARCHAR, `candidate_ids` VARCHAR, `decision_id` VARCHAR

### conflicts.parquet（排序鍵：conflict_id）

`conflict_id` VARCHAR, `code` VARCHAR, `category` VARCHAR, `severity` VARCHAR, `race_ref` VARCHAR, `entity_key` VARCHAR, `field` VARCHAR, `value_a` VARCHAR, `src_a` VARCHAR, `ref_a` VARCHAR, `value_b` VARCHAR, `src_b` VARCHAR, `ref_b` VARCHAR, `resolved_by` VARCHAR, `blocks_freeze` BOOLEAN, `message` VARCHAR

### exclusions.parquet（排序鍵：table_name, row_id, reason）

`table_name` VARCHAR, `row_id` VARCHAR, `reason` VARCHAR, `detail` VARCHAR

### evidence.parquet（排序鍵：file_sha256, acq_id）

`file_sha256` VARCHAR, `acq_id` VARCHAR, `file_name` VARCHAR, `method` VARCHAR, `url` VARCHAR, `fetched_at_utc` TIMESTAMP, `http_status` INTEGER, `last_modified_raw` VARCHAR, `etag` VARCHAR, `wayback_timestamp_utc` TIMESTAMP, `wayback_digest` VARCHAR, `printed_issue_time_utc` TIMESTAMP, `printed_issue_locator` VARCHAR, `user_record_time_utc` TIMESTAMP, `user_record_ref` VARCHAR, `published_at_utc` TIMESTAMP, `evidence_grade` VARCHAR, `evidence_ref` VARCHAR, `pdf_source_file_id` VARCHAR, `pdf_original_name` VARCHAR, `pdf_page_count` INTEGER, `acq_source_file_id` VARCHAR

## 衝突代碼

| 代碼 | 類別 | 嚴重度 | 可用決議 |
|---|---|---|---|
| RACE_UNVERIFIED | 賽事身份 | CRITICAL | 修正資料 |
| RACE_MAP_AMBIGUOUS | 賽事身份 | CRITICAL | 修正資料 |
| RACE_FIELD_MISMATCH | 賽事身份 | CRITICAL | CONFLICT_ACCEPT_SOURCE |
| TARGET_CARD_UNPROVEN | 出賽名單 | CRITICAL | 修正資料 |
| HORSE_NAME_MISMATCH | 馬匹配對 | CRITICAL | ALIAS_CONFIRM／CONFLICT_ACCEPT_SOURCE |
| HORSE_ID_COLLISION | 馬匹配對 | CRITICAL | 修正資料 |
| RUNNER_SET_MISMATCH | 出賽名單 | CRITICAL | CONFLICT_ACCEPT_SOURCE |
| RUNNER_SADDLE_MISMATCH | 出賽名單 | CRITICAL | CONFLICT_ACCEPT_SOURCE |
| RUNNER_STATUS_MISMATCH | 出賽名單 | CRITICAL | CONFLICT_ACCEPT_SOURCE |
| RUNNER_DUPLICATE | 出賽名單 | CRITICAL | 修正資料 |
| VERSION_TIE | 出賽名單 | CRITICAL | 修正資料 |
| DECISION_CONFLICT | 人工決議 | CRITICAL | 修正資料 |
| FIELD_VALUE_MISMATCH | 官方欄位 | WARNING | 修正資料 |
| PP_VALUE_MISMATCH | 歷史賽果 | WARNING | 修正資料 |
| ALIAS_PENDING | 馬匹配對 | WARNING | ALIAS_CONFIRM／ALIAS_REJECT |
| RUNNER_DROPPED_IN_VERSION | 出賽名單 | WARNING | 修正資料 |
| CAPTURED_BEFORE_PUBLISHED | 時間 | WARNING | 修正資料 |
| POST_TIME_ADJUSTED | 賽事身份 | INFO | 修正資料 |
| PERSON_NAME_FORMAT | 官方欄位 | INFO | 修正資料 |

凍結閘門：沒有未解決的 CRITICAL → FROZEN（寫 data/snapshots/）；否則 BLOCKED（只寫 out/diagnostics/，exit 2）。
