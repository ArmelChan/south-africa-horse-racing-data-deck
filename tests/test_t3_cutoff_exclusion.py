"""T3：截止後公布的資料和目標場次賽果不進賽前快照。"""

import json
from datetime import datetime

import pytest
import synth
from conftest import field, import_v1, import_v2, run_cli, snapshot

from racedeck.snapshot import TABLE_ORDER, read_dicts

pytestmark = pytest.mark.t3

AS_OF_1_UTC = datetime(2026, 10, 17, 1, 0)


def test_post_cutoff_and_target_results_excluded(root, dataset):
    import_v1(root, dataset)
    import_v2(root, dataset)  # 截止 1 之後才有的 v2（退出）及目標場次賽果
    sid, out = snapshot(root, synth.AS_OF_1)
    d = root / "data/snapshots" / sid
    t = {n: read_dicts(d / f"{n}.parquet") for n in TABLE_ORDER}
    for name in ("past_performances", "observations", "connection_stats"):
        for r in t[name]:
            assert r["available_at_utc"] is not None and r["available_at_utc"] <= AS_OF_1_UTC, (name, r)
    values = {o["value_raw"] for o in t["observations"]}
    assert "99" not in values  # 截止後才公布的評分
    assert "55" not in values  # 沒有公布／擷取時間：無法證明可用
    # 目標場次本身的往績、目標當日的往績都不在
    assert all(str(p["run_local_date"]) < synth.LOCAL_DATE for p in t["past_performances"])
    # 使用截止前的 v1 狀態
    bravo = next(r for r in t["runners"] if r["horse_name_hkjc"] == "SYN BRAVO")
    assert bravo["status_resolved"] == "RUNNER"
    # 目標場次賽果：快照沒有讀取 race_results
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    assert all(i["kind"] != "target_results" for i in manifest["inputs"])
    blob = b"".join((d / f"{n}.parquet").read_bytes() for n in TABLE_ORDER)
    assert b"SYNTHETIC results R3" not in blob
    # 研究包亦沒有賽果欄
    code, _ = run_cli(root, "report", "--snapshot", sid)
    assert code == 0
    header = (root / "out/reports" / sid / "runners.csv").read_text(encoding="utf-8-sig").splitlines()[0].lower()
    assert "finish" not in header and "result" not in header


def test_later_cutoff_sees_later_data(root, dataset):
    import_v1(root, dataset)
    import_v2(root, dataset)
    sid, out = snapshot(root, synth.AS_OF_2)
    assert field(out, "scratched") == "1"
    d = root / "data/snapshots" / sid
    assert "99" in {o["value_raw"] for o in read_dicts(d / "observations.parquet")}


def test_as_of_not_before_post_time_refused(root, dataset):
    import_v1(root, dataset)
    code, out = run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", "2026-10-17T18:30:00+08:00")
    assert code == 1 and "不早於" in out
    assert not (root / "data/snapshots").exists() or not any((root / "data/snapshots").iterdir())
    code, out = run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", "2026-10-17T09:00:00")
    assert code == 1 and "偏移" in out


def test_card_only_captured_after_cutoff_gives_blocked_diagnostic(root, dataset):
    """HKJC 排位表只有截止後擷取、沒有證據的版本 → 不能列出賽前名單，只出 BLOCKED 診斷包。"""
    for kind, source, key in (
        ("acquisition_log", "SYN_ACQ", "acq"),
        ("hkjc_pdf", "SYN_HKJC", "pdf_v2"),
        ("hkjc_racecard", "SYN_HKJC", "hkjc_v2"),
        ("local_racecard", "SYN_LOCAL", "local_v1"),
    ):
        code, out = run_cli(root, "import", "--kind", kind, "--source", source, str(dataset.path(key)))
        assert code == 0, out
    code, out = run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", synth.AS_OF_1)
    assert code == 2 and "status=BLOCKED" in out and "TARGET_CARD_UNPROVEN" in out, out
    assert field(out, "runners") == "0"
    sid = field(out, "snapshot")
    assert not (root / "data/snapshots").exists()
    code, out = run_cli(root, "report", "--snapshot", sid)
    assert code == 0
    md = (root / "out/reports" / sid / "research.md").read_text(encoding="utf-8")
    assert "診斷報告—未凍結（BLOCKED）" in md and "截止前沒有可證明可用的 HKJC 排位表版本" in md
