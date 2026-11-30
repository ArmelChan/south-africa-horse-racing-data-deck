"""T5：關鍵欄位衝突阻止正式凍結；只出診斷包，保留兩邊原值及來源。"""

import csv

import pytest
import synth
from conftest import run_cli

from racedeck.snapshot import read_dicts

pytestmark = pytest.mark.t5


def _distance(rows):
    for r in rows:
        if r["local_race_no"] == 3:
            r["distance_m"] = 1400


def _name(rows):
    for r in rows:
        if r["local_race_no"] == 4 and r["saddle_no"] == 4:
            r["horse_name_raw"] = "SYN KILOWATT"


def _missing(rows):
    rows[:] = [r for r in rows if not (r["local_race_no"] == 6 and r["saddle_no"] == 8)]


def _status(rows):
    for r in rows:
        if r["horse_name_raw"] == "SYN HOTEL":
            r["status"] = "SCRATCHED"


def _weight(rows):
    for r in rows:
        if r["horse_name_raw"] == "SYN INDIA":
            r["weight_raw"] = "62.0"


def _build(tmp_path, mutator):
    ds = synth.write_dataset(tmp_path / "data_in", local_mutator=mutator)
    root = tmp_path / "root"
    code, out = run_cli(root, "import", "--batch", str(ds.path("plan_v1")))
    assert code == 0, out
    return root


@pytest.mark.parametrize(
    "mutator,code_expected,field_name",
    [
        (_distance, "RACE_FIELD_MISMATCH", "distance_m"),
        (_name, "HORSE_NAME_MISMATCH", "horse_name"),
        (_missing, "RUNNER_SET_MISMATCH", "runner"),
        (_status, "RUNNER_STATUS_MISMATCH", "status"),
    ],
)
def test_critical_conflict_blocks_freeze(tmp_path, mutator, code_expected, field_name):
    root = _build(tmp_path, mutator)
    code, out = run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", synth.AS_OF_1)
    assert code == 2, out
    assert "status=BLOCKED" in out
    assert not (root / "data/snapshots").exists() or not any((root / "data/snapshots").iterdir())
    diag = list((root / "out/diagnostics").iterdir())
    assert len(diag) == 1
    conflicts = read_dicts(diag[0] / "conflicts.parquet")
    hit = [c for c in conflicts if c["code"] == code_expected]
    assert hit and hit[0]["field"] == field_name and hit[0]["blocks_freeze"]
    c = hit[0]
    assert c["src_a"] == "SYN_HKJC" and c["src_b"] == "SYN_LOCAL"
    assert c["ref_a"] or c["ref_b"]
    assert c["value_a"] is not None or c["value_b"] is not None
    code, out = run_cli(root, "report", "--snapshot", diag[0].name)
    assert code == 0
    md = (root / "out/reports" / diag[0].name / "research.md").read_text(encoding="utf-8")
    assert "診斷報告—未凍結（BLOCKED）" in md


def test_weight_only_difference_does_not_block(tmp_path):
    root = _build(tmp_path, _weight)
    code, out = run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", synth.AS_OF_1)
    assert code == 0 and "status=FROZEN" in out, out
    sid = out.split("snapshot=")[1].split()[0]
    conflicts = read_dicts(root / "data/snapshots" / sid / "conflicts.parquet")
    assert any(c["code"] == "FIELD_VALUE_MISMATCH" and c["field"] == "weight" and not c["blocks_freeze"] for c in conflicts)


def test_resolution_unblocks(tmp_path):
    root = _build(tmp_path, _status)
    code, out = run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", synth.AS_OF_1)
    assert code == 2
    diag = next((root / "out/diagnostics").iterdir())
    c = next(c for c in read_dicts(diag / "conflicts.parquet") if c["code"] == "RUNNER_STATUS_MISMATCH")
    dec = tmp_path / "SYNTHETIC_decision.csv"
    with open(dec, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["decision_type", "target_key", "chosen_source_id", "reviewer", "reviewed_at", "note"])
        w.writerow(["CONFLICT_ACCEPT_SOURCE", c["conflict_id"], "SYN_LOCAL", "SYNTHETIC reviewer", "2026-10-16T23:30:00+08:00", "本地官方較新"])
    code, out = run_cli(root, "import", "--kind", "manual_decisions", "--source", "SYN_MANUAL", str(dec))
    assert code == 0, out
    code, out = run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", synth.AS_OF_1)
    assert code == 0 and "status=FROZEN" in out, out
    sid = out.split("snapshot=")[1].split()[0]
    hotel = next(r for r in read_dicts(root / "data/snapshots" / sid / "runners.parquet") if r["horse_name_hkjc"] == "SYN HOTEL")
    assert hotel["status_resolved"] == "SCRATCHED" and hotel["status_source"] == "SYN_LOCAL"
