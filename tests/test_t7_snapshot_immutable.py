"""T7：新版本不得改寫舊快照。"""

import json
import stat

import duckdb
import pytest
import synth
from conftest import CONFIG, field, import_v1, import_v2, run_cli, sha_tree, snapshot

from racedeck.context import open_context
from racedeck.errors import SnapshotImmutableError
from racedeck.identity import MeetingBuilder
from racedeck.snapshot import build_snapshot, materialize, to_tables
from racedeck.timeutil import parse_dt_offset

pytestmark = pytest.mark.t7


def _db_row(root, sid):
    con = duckdb.connect(str(root / "data/db/racedeck.duckdb"), read_only=True)
    try:
        return con.execute("SELECT * FROM snapshots WHERE snapshot_id = ?", [sid]).fetchall()
    finally:
        con.close()


def test_new_versions_never_rewrite_old_snapshot(root, dataset):
    import_v1(root, dataset)
    s1, _ = snapshot(root, synth.AS_OF_1)
    d1 = root / "data/snapshots" / s1
    before = sha_tree(d1)
    row_before = _db_row(root, s1)
    for p in d1.iterdir():
        assert stat.S_IMODE(p.stat().st_mode) & 0o222 == 0  # 唯讀

    import_v2(root, dataset)  # 新版本（退出）＋賽果
    s2, out = snapshot(root, synth.AS_OF_2)
    assert s2 != s1 and field(out, "scratched") == "1"
    assert sha_tree(d1) == before and _db_row(root, s1) == row_before

    # 以原截止時間重建：截止後的新資料不構成內容 → 同一 ID，no-op
    s1b, out = snapshot(root, synth.AS_OF_1)
    assert s1b == s1 and field(out, "write") == "IDENTICAL_NOOP"
    assert sha_tree(d1) == before

    # 程式版本改變 → 新 ID，舊快照不變
    ctx = open_context(root, CONFIG)
    try:
        ctx.code = {**ctx.code, "fingerprint": "0" * 64}
        o = build_snapshot(ctx, synth.MEETING, parse_dt_offset(synth.AS_OF_1))
        assert o.snapshot_id != s1 and o.write == "CREATED"
    finally:
        ctx.close()
    assert sha_tree(d1) == before

    # 直接嘗試把不同內容寫入舊快照目錄 → 拒絕
    ctx = open_context(root, CONFIG)
    try:
        res = MeetingBuilder(ctx.con, ctx.cfg, synth.MEETING, parse_dt_offset(synth.AS_OF_2)).build()
        tables = to_tables(ctx, res)
        manifest = json.loads((d1 / "manifest.json").read_text(encoding="utf-8"))
        with pytest.raises(SnapshotImmutableError):
            materialize(ctx, root / "data/snapshots", s1, tables, {k: manifest[k] for k in ("snapshot_id", "status", "meeting_key")})
    finally:
        ctx.close()
    assert sha_tree(d1) == before
    code, out = run_cli(root, "validate", "--snapshot", s1)
    assert code == 0 and "integrity=OK" in out


def test_tampered_file_detected(root, dataset):
    import_v1(root, dataset)
    s1, _ = snapshot(root, synth.AS_OF_1)
    p = root / "data/snapshots" / s1 / "runners.parquet"
    p.chmod(0o644)
    p.write_bytes(p.read_bytes() + b"x")
    code, out = run_cli(root, "validate", "--snapshot", s1)
    assert code == 3 and "integrity=FAIL" in out
