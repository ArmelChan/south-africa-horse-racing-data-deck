"""T4：沒有外部往績的馬仍出現在報告。"""

import csv
import io

import pytest
import synth
from conftest import import_v1, import_v2, run_cli, snapshot

from racedeck.snapshot import read_dicts

pytestmark = pytest.mark.t4


def _rows(path):
    raw = path.read_bytes()
    assert raw[:3] == b"\xef\xbb\xbf"
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))


def test_all_runners_listed_even_without_external_data(root, dataset):
    import_v1(root, dataset)
    sid, _ = snapshot(root)
    code, out = run_cli(root, "report", "--snapshot", sid)
    assert code == 0, out
    pack = root / "out/reports" / sid
    rows = _rows(pack / "runners.csv")
    assert len(rows) == 32
    by = {r["horse_name_hkjc"]: r for r in rows}
    for name in synth.NO_EXTERNAL:
        r = by[name]
        assert r["pp_available_n"] == "0"
        assert r["rating[SYN_RTG]"] == "未知"
        assert r["official_rating[SYN_MR]"] == "未知"
        assert r["last5_positions"] == "未知"
    assert by["SYN ALPHA"]["pp_available_n"] == "7" and by["SYN ALPHA"]["pp_shown_n"] == "5"
    assert by["SYN CHARLIE"]["pp_available_n"] == "3"
    md = (pack / "research.md").read_text(encoding="utf-8")
    assert "截止前可用 3 次，不足 5 次" in md
    assert "無已知往績（截止前可用 0 次）" in md
    assert md.count("#### ") == 32
    # 缺值在 Parquet 保留 NULL，報告寫「未知」
    races = read_dicts(root / "data/snapshots" / sid / "races.parquet")
    assert all(r["race_name_hkjc"] is None for r in races)
    assert "| 賽名 | 未知 |" in md


def test_scratched_runner_still_listed(root, dataset):
    import_v1(root, dataset)
    import_v2(root, dataset)
    sid, _ = snapshot(root, synth.AS_OF_2)
    run_cli(root, "report", "--snapshot", sid)
    rows = _rows(root / "out/reports" / sid / "runners.csv")
    assert len(rows) == 32
    assert {r["horse_name_hkjc"]: r for r in rows}["SYN BRAVO"]["status_resolved"] == "SCRATCHED"
