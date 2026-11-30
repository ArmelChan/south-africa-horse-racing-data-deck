"""T1：同檔匯入兩次，記錄數不變。"""

import duckdb
import pytest
from conftest import import_v1, run_cli

pytestmark = pytest.mark.t1


def _counts(root):
    con = duckdb.connect(str(root / "data/db/racedeck.duckdb"), read_only=True)
    try:
        tables = [r[0] for r in con.execute("SELECT table_name FROM information_schema.tables ORDER BY 1").fetchall()]
        return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables if t != "run_log"}
    finally:
        con.close()


def test_same_file_twice_is_noop(root, dataset):
    import_v1(root, dataset)
    before = _counts(root)
    code, out = run_cli(root, "import", "--batch", str(dataset.path("plan_v1")))
    assert code == 0
    assert "imported=0 noop=8 rejected=0" in out
    assert _counts(root) == before
    con = duckdb.connect(str(root / "data/db/racedeck.duckdb"), read_only=True)
    try:
        outcomes = [r[0] for r in con.execute("SELECT outcome FROM run_log WHERE command='import' ORDER BY started_at_utc").fetchall()]
    finally:
        con.close()
    assert outcomes[-1] == "NOOP"


def test_resaved_variant_crlf_bom_is_noop(root, dataset, tmp_path):
    import_v1(root, dataset)
    before = _counts(root)
    raw = dataset.path("hkjc_v1").read_bytes().decode("utf-8-sig")
    variant = tmp_path / "resaved_by_excel.csv"
    variant.write_bytes(raw.replace("\n", "\r\n").encode("utf-8"))  # 去 BOM、改 CRLF
    code, out = run_cli(root, "import", "--kind", "hkjc_racecard", "--source", "SYN_HKJC", str(variant))
    assert code == 0 and out.startswith("NOOP"), out
    assert _counts(root) == before


def test_same_bytes_other_kind_rejected(root, dataset):
    import_v1(root, dataset)
    before = _counts(root)
    code, out = run_cli(root, "import", "--kind", "local_racecard", "--source", "SYN_LOCAL", str(dataset.path("hkjc_v1")))
    assert code == 1 and "REJECTED" in out
    assert _counts(root) == before
