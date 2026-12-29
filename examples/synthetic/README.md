# SYNTHETIC 示範資料

本目錄全部是 **SYNTHETIC（合成）資料**，只用於程式測試及 README 示範，不是真實賽事，亦不計入任何交付。

- 馬場：`SYNTHETIC PARK`（代碼 `SYN`，時區 Africa/Johannesburg）；賽日 2026-10-17；本地 R3–R6 ＝ HKJC S1 第 1–4 場。
- 來源一律以 `SYN_` 開頭（見 `config/sources.csv`，`synthetic=true`）；快照不准混合 SYNTHETIC 與真實來源。
- `import_plan_v1.csv`：擷取紀錄、HKJC PDF＋排位表 v1、本地排位表 v1、官方及媒體往績、觀測、騎練統計。
- `import_plan_v2.csv`：HKJC PDF＋排位表 v2、本地排位表 v2（同一匹退出）、目標場次賽果（只供測試隔離）。
- `import_plan_conflict.csv`：本地排位表途程不符＋同馬號不同馬名，用於示範關鍵衝突阻止凍結。

重新產生：

```bash
python tests/synth.py examples/synthetic
```
