"""核准清單下載器：拒絕賽果網址、記錄實際擷取時間及標頭、不覆寫、產出可匯入的擷取紀錄。"""

import csv
import http.server
import sys
import threading
from functools import partial

import pytest
from conftest import REPO, run_cli

sys.path.insert(0, str(REPO / "tools"))
import fetch_approved  # noqa: E402

pytestmark = pytest.mark.guard


@pytest.fixture
def server(tmp_path, monkeypatch):
    site = tmp_path / "site"
    site.mkdir()
    (site / "SYNTHETIC_card.pdf").write_bytes(b"%PDF-1.4 SYNTHETIC")
    handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    yield f"http://127.0.0.1:{httpd.server_address[1]}", site
    httpd.shutdown()


def test_fetch_logs_headers_and_refuses_results(server, tmp_path, root):
    base, site = server
    lst = tmp_path / "approved.csv"
    with open(lst, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["url", "save_as", "purpose"])
        w.writerow([f"{base}/SYNTHETIC_card.pdf", "SYNTHETIC_card.pdf", "SYNTHETIC test"])
        w.writerow([f"{base}/race-results.pdf", "x.pdf", "must be refused"])
    out = tmp_path / "raw"
    code = fetch_approved.main(["--list", str(lst), "--out", str(out)])
    assert code == 1  # 有一個網址被拒
    assert (out / "SYNTHETIC_card.pdf").exists() and not (out / "x.pdf").exists()
    logs = list(out.glob("acquisition_log_*.csv"))
    assert len(logs) == 1
    row = next(csv.DictReader(open(logs[0], encoding="utf-8-sig")))
    assert row["http_status"] == "200" and row["last_modified_raw"] and row["fetched_at"].endswith("Z")
    # 再跑一次：內容相同 → 不重存、不新增紀錄
    code = fetch_approved.main(["--list", str(lst), "--out", str(out)])
    assert len(list(out.glob("acquisition_log_*.csv"))) == 1
    # 擷取紀錄可匯入（E2：Last-Modified）
    code, msg = run_cli(root, "import", "--kind", "acquisition_log", "--source", "SYN_ACQ", str(logs[0]))
    assert code == 0, msg
