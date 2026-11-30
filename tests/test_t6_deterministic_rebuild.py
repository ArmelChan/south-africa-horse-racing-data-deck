"""T6：相同輸入、截止時間及程式版本重跑，快照內容一致。"""

import pytest
from conftest import field, import_v1, run_cli, sha_tree, snapshot

pytestmark = pytest.mark.t6

REVERSE_ORDER = [
    ("connection_stats", "SYN_MEDIA_A", "stats"),
    ("observations", "SYN_MEDIA_A", "obs"),
    ("past_performances", "SYN_MEDIA_A", "pp_media"),
    ("past_performances", "SYN_LOCAL", "pp_official"),
    ("local_racecard", "SYN_LOCAL", "local_v1"),
    ("hkjc_pdf", "SYN_HKJC", "pdf_v1"),
    ("acquisition_log", "SYN_ACQ", "acq"),
    ("hkjc_racecard", "SYN_HKJC", "hkjc_v1"),
]


def test_rerun_and_fresh_rebuild_identical(tmp_path, dataset):
    a = tmp_path / "A"
    import_v1(a, dataset)
    sid_a, out1 = snapshot(a)
    code, out2 = run_cli(a, "snapshot", "--meeting", "ZA-SYN-20261017", "--as-of", "2026-10-17T09:00:00+08:00")
    assert code == 0 and field(out2, "write") == "IDENTICAL_NOOP" and field(out2, "snapshot") == sid_a
    assert run_cli(a, "report", "--snapshot", sid_a)[0] == 0
    code, out = run_cli(a, "report", "--snapshot", sid_a)
    assert code == 0 and field(out, "write") == "IDENTICAL_NOOP"

    b = tmp_path / "B"
    for kind, source, key in REVERSE_ORDER:
        code, out = run_cli(b, "import", "--kind", kind, "--source", source, str(dataset.path(key)))
        assert code == 0, out
    sid_b, _ = snapshot(b)
    assert sid_b == sid_a
    snap_a = sha_tree(a / "data/snapshots" / sid_a)
    snap_b = sha_tree(b / "data/snapshots" / sid_b)
    assert snap_a == snap_b  # Parquet 及 manifest 位元組相同
    assert run_cli(b, "report", "--snapshot", sid_b)[0] == 0
    assert sha_tree(a / "out/reports" / sid_a) == sha_tree(b / "out/reports" / sid_b)
