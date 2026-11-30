"""README 端到端流程（用已提交的 SYNTHETIC 範例，以子程序執行 CLI）。"""

import subprocess
import sys

import pytest
from conftest import CONFIG, REPO

pytestmark = pytest.mark.e2e
EX = REPO / "examples" / "synthetic"


def rd(root, *args):
    p = subprocess.run(
        [sys.executable, "-m", "racedeck", "--root", str(root), "--config", str(CONFIG), *args],
        capture_output=True, text=True, cwd=REPO,
    )
    return p.returncode, p.stdout + p.stderr


def val(out, key):
    for tok in out.split():
        if tok.startswith(key + "="):
            return tok.split("=", 1)[1]
    return None


def test_readme_flow(tmp_path):
    demo = tmp_path / "demo"
    code, out = rd(demo, "import", "--batch", str(EX / "import_plan_v1.csv"))
    assert code == 0 and "imported=8 noop=0 rejected=0 exit=0" in out, out
    code, out = rd(demo, "import", "--batch", str(EX / "import_plan_v1.csv"))
    assert code == 0 and "imported=0 noop=8 rejected=0 exit=0" in out, out
    code, out = rd(demo, "validate")
    assert code == 0 and "critical=0" in out, out
    code, out = rd(demo, "snapshot", "--meeting", "ZA-SYN-20261017", "--as-of", "2026-10-17T09:00:00+08:00")
    assert code == 0 and val(out, "status") == "FROZEN" and val(out, "runners") == "32" and val(out, "scratched") == "0", out
    s1 = val(out, "snapshot")
    code, out = rd(demo, "snapshot", "--meeting", "ZA-SYN-20261017", "--as-of", "2026-10-17T09:00:00+08:00")
    assert code == 0 and val(out, "write") == "IDENTICAL_NOOP" and val(out, "snapshot") == s1
    code, out = rd(demo, "report", "--snapshot", s1)
    assert code == 0 and val(out, "status") == "FROZEN"
    assert (demo / "out/reports" / s1 / "runners.csv").read_bytes()[:3] == b"\xef\xbb\xbf"
    code, out = rd(demo, "validate", "--snapshot", s1)
    assert code == 0 and "integrity=OK" in out
    code, out = rd(demo, "import", "--batch", str(EX / "import_plan_v2.csv"))
    assert code == 0 and "imported=4 noop=0 rejected=0" in out, out
    code, out = rd(demo, "snapshot", "--meeting", "ZA-SYN-20261017", "--as-of", "2026-10-17T16:00:00+08:00")
    assert code == 0 and val(out, "scratched") == "1" and val(out, "snapshot") != s1
    code, out = rd(demo, "validate", "--snapshot", s1)
    assert code == 0 and "integrity=OK" in out

    dc = tmp_path / "demo_conflict"
    code, out = rd(dc, "import", "--batch", str(EX / "import_plan_conflict.csv"))
    assert code == 0, out
    code, out = rd(dc, "snapshot", "--meeting", "ZA-SYN-20261017", "--as-of", "2026-10-17T09:00:00+08:00")
    assert code == 2 and val(out, "status") == "BLOCKED" and val(out, "critical") == "2", out
    assert not (dc / "data/snapshots").exists()
    sd = val(out, "snapshot")
    code, out = rd(dc, "report", "--snapshot", sd)
    assert code == 0
    q = (dc / "out/reports" / sd / "quality.md").read_text(encoding="utf-8")
    assert "RACE_FIELD_MISMATCH" in q and "HORSE_NAME_MISMATCH" in q
    r = (dc / "out/reports" / sd / "research.md").read_text(encoding="utf-8")
    assert "診斷報告—未凍結（BLOCKED）" in r
