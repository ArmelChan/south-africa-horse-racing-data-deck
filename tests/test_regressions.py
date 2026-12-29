"""迴歸測試：後補資料不得令同一快照 ID 對應不同內容；未能證明的場次不得靜默略過。"""

import csv
import http.server
import sys
import threading

import pytest
import synth
from conftest import REPO, field, import_v1, import_v2, run_cli, snapshot

from racedeck.importer import content_fingerprint_csv, read_csv_bytes
from racedeck.snapshot import read_dicts

sys.path.insert(0, str(REPO / "tools"))
import fetch_approved  # noqa: E402

pytestmark = pytest.mark.guard
R06 = f"{synth.MEETING}-R06"


def _imp(root, kind, source, path):
    code, out = run_cli(root, "import", "--kind", kind, "--source", source, str(path))
    assert code == 0, out
    return out


def _load(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _save(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return path


def _snap(root, *extra):
    return run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", synth.AS_OF_1, *extra)


def _conflicts(root, sid, base="out/diagnostics"):
    return read_dicts(root / base / sid / "conflicts.parquet")


def test_post_cutoff_local_card_does_not_change_blocked_diagnostic(root, dataset):
    for kind, source, key in (("acquisition_log", "SYN_ACQ", "acq"), ("hkjc_pdf", "SYN_HKJC", "pdf_v1"), ("hkjc_racecard", "SYN_HKJC", "hkjc_v1")):
        _imp(root, kind, source, dataset.path(key))
    s1, out = snapshot(root, expect=2)
    assert "RACE_UNVERIFIED" in out
    _imp(root, "local_racecard", "SYN_LOCAL", dataset.path("local_v2"))  # 截止後才擷取
    s2, out = snapshot(root, expect=2)
    assert s2 == s1 and field(out, "write") == "IDENTICAL_NOOP"


def test_version_tie_after_freeze_gets_new_id(root, dataset, tmp_path):
    import_v1(root, dataset)
    s1, _ = snapshot(root)

    def fp(path):
        header, records, _ = read_csv_bytes(path.read_bytes())
        return content_fingerprint_csv("hkjc_racecard", "SYN_HKJC", header, records)

    original = fp(dataset.path("hkjc_v1"))
    for draw in range(20, 80):  # 選一個排序在原檔之後的變體，令原檔仍是採用版本
        rows = _load(dataset.path("hkjc_v1"))
        rows[0]["draw"] = str(draw)
        variant = _save(tmp_path / "SYNTHETIC_tie.csv", rows)
        if fp(variant) > original:
            break
    _imp(root, "hkjc_racecard", "SYN_HKJC", variant)
    s2, out = snapshot(root, expect=2)
    assert "VERSION_TIE" in out and s2 != s1


def test_version_tie_in_other_meeting_does_not_block(root, dataset, tmp_path):
    import_v1(root, dataset)
    for draw in ("1", "2"):
        rows = [r for r in _load(dataset.path("local_v1")) if r["local_race_no"] == "3"]
        for r in rows:
            r["local_date"] = "2026-10-24"
        rows[0]["draw"] = draw
        _imp(root, "local_racecard", "SYN_LOCAL", _save(tmp_path / f"SYNTHETIC_other_{draw}.csv", rows))
    _, out = snapshot(root)
    assert "status=FROZEN" in out


def test_backfilled_older_version_gets_new_id(root, dataset, tmp_path):
    import_v1(root, dataset)
    s1, _ = snapshot(root)
    rows = _load(dataset.path("local_v1"))
    rows.append({**rows[0], "saddle_no": "9", "horse_name_raw": "SYN EXTRA"})
    for r in rows:
        r["captured_at"] = "2026-10-15T21:00:00+08:00"
    _imp(root, "local_racecard", "SYN_LOCAL", _save(tmp_path / "SYNTHETIC_older.csv", rows))
    s2, _ = snapshot(root)
    assert s2 != s1
    assert any(c["code"] == "RUNNER_DROPPED_IN_VERSION" for c in _conflicts(root, s2, "data/snapshots"))


def test_decision_conflict_after_freeze_gets_new_id(root, dataset, tmp_path):
    import_v1(root, dataset)
    s1, _ = snapshot(root)
    base = {"decision_type": "CONFLICT_ACCEPT_SOURCE", "target_key": "C_synthetic", "reviewer": "SYNTHETIC", "reviewed_at": "2026-10-16T23:00:00+08:00"}
    rows = [{**base, "chosen_source_id": s} for s in ("SYN_HKJC", "SYN_LOCAL")]
    _imp(root, "manual_decisions", "SYN_MANUAL", _save(tmp_path / "SYNTHETIC_dec.csv", rows))
    s2, out = snapshot(root, expect=2)
    assert "DECISION_CONFLICT" in out and s2 != s1


def test_requested_race_without_proven_card_is_blocked(tmp_path):
    def drop_r06(rows):
        rows[:] = [r for r in rows if r["hkjc_race_no"] != 4]

    ds = synth.write_dataset(tmp_path / "in", hkjc_mutator=drop_r06)
    root = tmp_path / "root"
    import_v1(root, ds)
    import_v2(root, ds)  # R06 只在截止後擷取的版本出現
    code, out = _snap(root, "--race", R06)
    assert code == 2 and "status=BLOCKED" in out and "TARGET_CARD_UNPROVEN" in out, out
    assert field(out, "runners") == "0"
    sid = field(out, "snapshot")
    code, rep = run_cli(root, "report", "--snapshot", sid)
    assert code == 0, rep
    assert R06 in (root / "out/reports" / sid / "quality.md").read_text(encoding="utf-8")
    # 不指定場次：凍結內容不受截止後資料影響，但要明示略過了哪一場
    code, out = _snap(root)
    assert code == 0 and "status=FROZEN" in out and "NOTICE" in out and R06 in out, out
    # 指定的場次有任何一個不存在 → 停止，不靜默略過
    code, out = _snap(root, "--race", f"{synth.MEETING}-R03", "--race", f"{synth.MEETING}-R99")
    assert code == 1 and "R99" in out, out


def test_pp_reimport_with_capture_time_is_not_dropped_as_duplicate(root, dataset, tmp_path):
    import_v1(root, dataset)
    row = {
        "horse_name_raw": "SYN ECHO", "anchor_race_id": f"{synth.MEETING}-R03", "anchor_saddle_no": "5", "run_venue_raw": synth.VENUE,
        "run_local_date": "2026-09-05", "distance_m": "1200", "finish_pos_raw": "2", "captured_at": "",
    }
    _imp(root, "past_performances", "SYN_LOCAL", _save(tmp_path / "SYNTHETIC_pp1.csv", [row]))
    out = _imp(root, "past_performances", "SYN_LOCAL", _save(tmp_path / "SYNTHETIC_pp2.csv", [{**row, "captured_at": "2026-10-16T22:00:00+08:00"}]))
    assert "dup_skipped=0" in out
    sid, _ = snapshot(root)
    pp = read_dicts(root / "data/snapshots" / sid / "past_performances.parquet")
    assert [p["finish_pos_raw"] for p in pp if p["horse_name_raw"] == "SYN ECHO"] == ["2"]


def test_accepting_source_resolves_status_with_zero_padded_saddle(tmp_path):
    def pad(rows):
        for r in rows:
            r["saddle_no"] = f"{int(r['saddle_no']):02d}"

    def missing(rows):
        rows[:] = [r for r in rows if not (r["local_race_no"] == 6 and r["saddle_no"] == 8)]

    ds = synth.write_dataset(tmp_path / "in", hkjc_mutator=pad, local_mutator=missing)
    root = tmp_path / "root"
    import_v1(root, ds)
    sid, _ = snapshot(root, expect=2)
    c = next(c for c in _conflicts(root, sid) if c["code"] == "RUNNER_SET_MISMATCH")
    dec = {"decision_type": "CONFLICT_ACCEPT_SOURCE", "target_key": c["conflict_id"], "chosen_source_id": "SYN_HKJC", "reviewer": "SYNTHETIC", "reviewed_at": "2026-10-16T23:00:00+08:00"}
    _imp(root, "manual_decisions", "SYN_MANUAL", _save(tmp_path / "SYNTHETIC_dec.csv", [dec]))
    sid, _ = snapshot(root)
    dune = next(r for r in read_dicts(root / "data/snapshots" / sid / "runners.parquet") if r["horse_name_hkjc"] == "SYN DUNE")
    assert dune["status_resolved"] == "RUNNER"


def test_downloader_refuses_redirect(tmp_path, monkeypatch):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _go(self):
            if self.path == "/card.pdf":
                self.send_response(302)
                self.send_header("Location", "/race-results.pdf")
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                if self.command == "GET":
                    self.wfile.write(b"%PDF-1.4 SYNTHETIC results")

        do_GET = do_HEAD = _go

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    try:
        lst = _save(tmp_path / "approved.csv", [{"url": f"http://127.0.0.1:{httpd.server_address[1]}/card.pdf", "save_as": "card.pdf", "purpose": "SYNTHETIC"}])
        assert fetch_approved.main(["--list", str(lst), "--out", str(tmp_path / "raw")]) == 1
        assert not (tmp_path / "raw/card.pdf").exists()
    finally:
        httpd.shutdown()


def test_latest_correction_within_same_source_is_primary(root, dataset, tmp_path):
    import_v1(root, dataset)
    row = {
        "horse_name_raw": "SYN ECHO", "anchor_race_id": f"{synth.MEETING}-R03", "anchor_saddle_no": "5", "run_venue_raw": synth.VENUE,
        "run_local_date": "2026-09-05", "distance_m": "1200", "finish_pos_raw": "4", "captured_at": "2026-09-06T10:00:00+08:00",
    }
    fixed = {**row, "finish_pos_raw": "2", "captured_at": "2026-10-10T10:00:00+08:00"}
    media = {**row, "finish_pos_raw": "7", "captured_at": "2026-10-12T10:00:00+08:00"}  # 較新，但媒體不得蓋過官方
    _imp(root, "past_performances", "SYN_LOCAL", _save(tmp_path / "SYNTHETIC_pp1.csv", [row]))
    _imp(root, "past_performances", "SYN_LOCAL", _save(tmp_path / "SYNTHETIC_pp2.csv", [fixed]))
    _imp(root, "past_performances", "SYN_MEDIA_A", _save(tmp_path / "SYNTHETIC_pp3.csv", [media]))
    sid, _ = snapshot(root)
    pp = [p for p in read_dicts(root / "data/snapshots" / sid / "past_performances.parquet") if p["horse_name_raw"] == "SYN ECHO"]
    assert len(pp) == 3 and [p["finish_pos_raw"] for p in pp if p["is_primary"]] == ["2"]


@pytest.mark.parametrize("column,value", [("source_horse_id", "SYN-X1"), ("foaling_date", "2019-09"), ("sire_raw", "SYN SIRE")])
def test_version_tie_detects_identity_only_difference(root, dataset, tmp_path, column, value):
    import_v1(root, dataset)
    rows = [{**r, column: r.get(column, "")} for r in _load(dataset.path("local_v1"))]
    rows[0][column] = value
    _imp(root, "local_racecard", "SYN_LOCAL", _save(tmp_path / "SYNTHETIC_tie.csv", rows))
    _, out = snapshot(root, expect=2)
    assert "VERSION_TIE" in out
