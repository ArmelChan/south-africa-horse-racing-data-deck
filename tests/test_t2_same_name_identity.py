"""T2：同名馬未確認身份時不自動合併。"""

import csv
import hashlib

import pytest
from conftest import import_v1, run_cli, sha_tree, snapshot

from racedeck.importer import alias_key
from racedeck.snapshot import read_dicts

pytestmark = pytest.mark.t2


def _snap_dir(root, sid):
    return root / "data/snapshots" / sid


def test_same_name_horses_not_merged(root, dataset, tmp_path):
    import_v1(root, dataset)
    sid, _ = snapshot(root)
    d = _snap_dir(root, sid)
    runners = read_dicts(d / "runners.parquet")
    saf = next(r for r in runners if r["horse_name_hkjc"] == "SYN SILVER ARROW")
    aus = next(r for r in runners if r["horse_name_hkjc"] == "SYN SILVER ARROW (AUS)")
    assert saf["horse_id"] != aus["horse_id"]
    assert saf["identity_scope"] == "CROSS_RACE" and saf["birth_cohort"] == 2022
    assert aus["birth_cohort"] == 2021

    pp = read_dicts(d / "past_performances.parquet")
    saf_pp = [p for p in pp if p["runner_key"] == saf["runner_key"]]
    # 只有同名、同後綴、同出生季（有馬齡）的那一仗被連結
    assert [(str(p["run_local_date"]), p["link_method"]) for p in saf_pp] == [("2026-09-26", "FULL_KEY")]
    assert not [p for p in pp if p["runner_key"] == aus["runner_key"]]

    aliases = {a["raw_name"] + "|" + (a["source_id"] or ""): a for a in read_dicts(d / "aliases.parquet") if a["entity_type"] == "HORSE" and a["ref_kind"] == "NAME_KEY"}
    statuses = sorted((a["raw_name"], a["source_id"], a["match_status"]) for a in aliases.values())
    assert ("SYN SILVER ARROW", "SYN_MEDIA_A", "PROPOSED") in statuses       # 無馬齡：唯一同名候選，不連結
    assert ("SYN SILVER ARROW", "SYN_LOCAL", "UNMATCHED") in statuses        # 出生季不同：不同馬
    assert ("SYN SILVER ARROW (AUS)", "SYN_MEDIA_A", "PROPOSED") in statuses  # 外國馬無出生年份：不連結

    # 人工確認後，新快照才連結；舊快照不變
    before = sha_tree(d)
    key = alias_key("HORSE", "SYN_MEDIA_A", "NAME_KEY", "SYN SILVER ARROW|SAF|?")
    dec = tmp_path / "SYNTHETIC_decisions.csv"
    with open(dec, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["decision_type", "target_key", "internal_id", "reviewer", "reviewed_at", "note"])
        w.writerow(["ALIAS_CONFIRM", key, saf["horse_id"], "SYNTHETIC reviewer", "2026-10-16T23:00:00+08:00", "核對血統後確認"])
    code, out = run_cli(root, "import", "--kind", "manual_decisions", "--source", "SYN_MANUAL", str(dec))
    assert code == 0, out
    sid2, _ = snapshot(root)
    assert sid2 != sid
    pp2 = read_dicts(_snap_dir(root, sid2) / "past_performances.parquet")
    linked = sorted((str(p["run_local_date"]), p["link_method"]) for p in pp2 if p["runner_key"] == saf["runner_key"])
    assert linked == [("2026-08-08", "MANUAL"), ("2026-09-26", "FULL_KEY")]
    assert sha_tree(d) == before
