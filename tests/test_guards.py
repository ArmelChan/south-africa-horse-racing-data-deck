"""守衛測試：媒體不覆寫官方、口徑、無排名欄、只增不改、無網絡、未啟用模組、SYNTHETIC 標記、證據規則。"""

import csv
import io
import re
from pathlib import Path

import pytest
import synth
from conftest import CONFIG, REPO, import_v1, run_cli, snapshot

from racedeck import downstream
from racedeck.errors import ModuleDisabledError
from racedeck.schemas import KINDS, template_header
from racedeck.snapshot import read_dicts

pytestmark = pytest.mark.guard
SRC = REPO / "src" / "racedeck"


def _write(path: Path, header: list[str], rows: list[list]) -> Path:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


def test_media_cannot_write_official_values(root, dataset, tmp_path):
    import_v1(root, dataset)
    f = _write(tmp_path / "SYNTHETIC_media_official.csv",
               ["entity_type", "race_id", "saddle_no", "field", "value_raw", "rating_system", "captured_at"],
               [["RUNNER", f"{synth.MEETING}-R03", "1", "official_rating", "120", "SYN_MR", "2026-10-16T22:00:00+08:00"]])
    code, out = run_cli(root, "import", "--kind", "observations", "--source", "SYN_MEDIA_A", str(f))
    assert code == 1 and "REJECTED" in out and "媒體不得寫官方值" in out
    code, out = run_cli(root, "import", "--kind", "local_racecard", "--source", "SYN_MEDIA_A", str(dataset.path("local_v1")))
    assert code == 1 and "不允許匯入" in out


def test_media_pp_does_not_override_official(root, dataset):
    import_v1(root, dataset)
    sid, _ = snapshot(root)
    pp = read_dicts(root / "data/snapshots" / sid / "past_performances.parquet")
    same_day = [p for p in pp if p["horse_name_raw"] == "SYN CHARLIE" and str(p["run_local_date"]) == "2026-10-03"]
    primary = [p for p in same_day if p["is_primary"]]
    assert len(same_day) == 2 and len(primary) == 1
    assert primary[0]["source_id"] == "SYN_LOCAL" and primary[0]["finish_pos_raw"] == "4"
    media = [p for p in same_day if not p["is_primary"]][0]
    assert media["finish_pos_raw"] == "9"  # 媒體值保留，但不覆寫官方
    conflicts = read_dicts(root / "data/snapshots" / sid / "conflicts.parquet")
    assert any(c["code"] == "PP_VALUE_MISMATCH" and c["value_a"] == "4" and c["value_b"] == "9" for c in conflicts)


def test_stats_keep_period_and_never_merge(root, dataset, tmp_path):
    f = _write(tmp_path / "SYNTHETIC_bad_stats.csv",
               ["subject_type", "jockey_name_raw", "definition_key", "starts", "wins", "period_label_raw", "captured_at"],
               [["JOCKEY", "S. SYNTH", "SYN_SEASON_ALL", "", "3", "season", "2026-10-16T22:00:00+08:00"],
                ["JOCKEY", "S. SYNTH", "SYN_SEASON_ALL", "5", "3", "", "2026-10-16T22:00:00+08:00"],
                ["JOCKEY", "S. SYNTH", "SYN_SEASON_ALL", "2", "3", "season", "2026-10-16T22:00:00+08:00"]])
    code, out = run_cli(root, "import", "--kind", "connection_stats", "--source", "SYN_MEDIA_A", str(f))
    assert code == 1 and "必填欄 starts" in out and "必須保留觀察期" in out and "勝出數大於出賽數" in out
    import_v1(root, dataset)
    sid, _ = snapshot(root)
    run_cli(root, "report", "--snapshot", sid)
    md = (root / "out/reports" / sid / "research.md").read_text(encoding="utf-8")
    assert "口徑 SYN_SEASON_ALL；觀察期 2026/27 season；出賽 40；勝出 7" in md
    assert "口徑 SYN_LAST30D（口徑未確認）；觀察期 last 30 days；出賽 12；勝出 3" in md
    assert "出賽 52" not in md


def test_no_ranking_columns_and_modules_disabled(root, dataset):
    import_v1(root, dataset)
    sid, _ = snapshot(root)
    run_cli(root, "report", "--snapshot", sid)
    header = (root / "out/reports" / sid / "runners.csv").read_text(encoding="utf-8-sig").splitlines()[0].lower()
    for word in ("rank", "score", "composite", "result", "finish", "dividend"):
        assert word not in header
    with pytest.raises(ModuleDisabledError):
        downstream.run("selection_core2_coverage4_reserve2")
    assert all(not m["enabled"] for m in downstream.disabled_modules())


def test_source_is_append_only_and_offline():
    text = "\n".join(p.read_text(encoding="utf-8") for p in SRC.rglob("*.py")) + (SRC / "sql" / "001_init.sql").read_text(encoding="utf-8")
    for pat in (r"\bUPDATE\s+\w+\s+SET\b", r"\bDELETE\s+FROM\b", r"\bDROP\s+TABLE\b", r"\bTRUNCATE\s+(TABLE\s+)?[A-Za-z_]", r"INSERT\s+OR\s+REPLACE", r"CREATE\s+OR\s+REPLACE\s+TABLE"):
        assert not re.search(pat, text, re.IGNORECASE), pat
    for pat in (r"^\s*import\s+(requests|socket|urllib)", r"^\s*from\s+(urllib|http\.client|requests)\b", r"^\s*import\s+http\.client"):
        assert not re.search(pat, text, re.MULTILINE), pat
    for mod in ("asof.py", "identity.py", "snapshot.py", "report.py"):
        body = (SRC / mod).read_text(encoding="utf-8")
        assert not re.search(r"(FROM|JOIN)\s+race_results", body, re.IGNORECASE), mod


def test_examples_and_fixtures_are_marked_synthetic():
    ex = REPO / "examples" / "synthetic"
    for p in ex.iterdir():
        assert p.name.startswith(("SYNTHETIC_", "import_plan_", "README")), p.name
    for plan in ex.glob("import_plan_*.csv"):
        for row in csv.DictReader(io.StringIO(plan.read_text(encoding="utf-8-sig"))):
            assert row["source_id"].startswith("SYN_"), row


def test_templates_match_schemas():
    for kind in KINDS:
        path = REPO / "templates" / f"{kind}.csv"
        raw = path.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")
        header = next(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        assert header == template_header(kind), kind


def test_evidence_and_backdating_rules(root, dataset, tmp_path):
    import_v1(root, dataset)
    hk = list(csv.DictReader(io.StringIO(dataset.path("hkjc_v1").read_text(encoding="utf-8-sig"))))
    header = list(hk[0].keys())
    # 倒填擷取時間：與 PDF 擷取紀錄不符
    rows = [dict(r) for r in hk]
    for r in rows:
        r["captured_at"] = "2026-10-16T08:00:00+08:00"
        r["horse_name_zh_raw"] = r["horse_name_zh_raw"] + "X"
    f = _write(tmp_path / "SYNTHETIC_backdated.csv", header, [[r[h] for h in header] for r in rows])
    code, out = run_cli(root, "import", "--kind", "hkjc_racecard", "--source", "SYN_HKJC", str(f))
    assert code == 1 and "不得倒填" in out
    # 有 published_at 但沒有證據等級
    rows = [dict(r) for r in hk]
    for r in rows:
        r["evidence_grade"] = ""
        r["horse_name_zh_raw"] = r["horse_name_zh_raw"] + "Y"
    f = _write(tmp_path / "SYNTHETIC_noevidence.csv", header, [[r[h] for h in header] for r in rows])
    code, out = run_cli(root, "import", "--kind", "hkjc_racecard", "--source", "SYN_HKJC", str(f))
    assert code == 1 and "證據等級" in out
    # PDF 頁碼超出範圍
    rows = [dict(r) for r in hk]
    rows[0]["pdf_page"] = "9"
    f = _write(tmp_path / "SYNTHETIC_badpage.csv", header, [[r[h] for h in header] for r in rows])
    code, out = run_cli(root, "import", "--kind", "hkjc_racecard", "--source", "SYN_HKJC", str(f))
    assert code == 1 and "頁碼超出範圍" in out
    # 擷取紀錄不收賽果網址
    f = _write(tmp_path / "SYNTHETIC_acq_results.csv",
               ["file_name", "file_sha256", "method", "url", "http_status", "fetched_at"],
               [["x.pdf", "a" * 64, "HTTP_GET", "https://example.invalid/race-results/x.pdf", "200", "2026-10-16T22:00:00+08:00"]])
    code, out = run_cli(root, "import", "--kind", "acquisition_log", "--source", "SYN_ACQ", str(f))
    assert code == 1 and "防賽果污染" in out


def test_non_utf8_csv_rejected(root, tmp_path):
    f = tmp_path / "SYNTHETIC_big5.csv"
    f.write_bytes("horse_name_raw\n合成馬\n".encode("big5"))
    code, out = run_cli(root, "import", "--kind", "past_performances", "--source", "SYN_LOCAL", str(f))
    assert code == 1 and "CSV UTF-8" in out


def test_synthetic_and_real_inputs_cannot_mix(root, dataset, tmp_path):
    import_v1(root, dataset)
    f = _write(tmp_path / "real_obs.csv",
               ["entity_type", "race_id", "saddle_no", "field", "value_raw", "rating_system", "captured_at"],
               [["RUNNER", f"{synth.MEETING}-R03", "1", "official_rating", "70", "MR", "2026-10-16T22:00:00+08:00"]])
    code, out = run_cli(root, "import", "--kind", "observations", "--source", "ZA_OFFICIAL", str(f))
    assert code == 0, out
    code, out = run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", synth.AS_OF_1)
    assert code == 1 and "不可混合" in out
