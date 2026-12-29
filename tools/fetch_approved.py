"""核准清單下載器（不跟連結、不爬網）。

只下載核准清單內明列的網址；每個網址先 HEAD 再 GET，記錄實際擷取時間（UTC）及 HTTP 標頭，
可選擇查詢 web.archive.org 在截止前的存檔（E1 證據）。輸出 acquisition_log CSV，供
`racedeck import --kind acquisition_log` 匯入。

- 網址含 result／results 一律拒絕（防賽果污染）。
- 不覆寫已存在的檔案：內容相同即略過；內容不同另存新檔名。

用法：
  python tools/fetch_approved.py --list approved_urls.csv --out data/raw/20261128_TUR_R7 [--wayback-cutoff 20261128130000]

approved_urls.csv 欄位：url,save_as,purpose
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

UA = "racedeck-acquire/0.1 (approved-list downloader)"
LOG_COLUMNS = [
    "file_name", "file_sha256", "file_sha1_b32", "method", "url", "fetched_at", "http_status", "last_modified_raw",
    "etag", "content_type", "content_length", "wayback_timestamp", "wayback_digest", "wayback_url", "printed_issue_time",
    "printed_issue_locator", "user_record_time", "user_record_ref", "notes",
]


def now_z() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟轉址：轉址目標不在核准清單內，亦可能是賽果頁。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"轉址至 {newurl}；不跟隨，如屬正確請把該網址加入核准清單", headers, fp)


def request(url: str, method: str, timeout: int = 60):
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA})
    return urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout)


def wayback_lookup(url: str, cutoff14: str, sha1_b32: str) -> dict:
    q = urllib.parse.urlencode({"url": url, "output": "json", "to": cutoff14, "fl": "timestamp,digest,statuscode,original"})
    with request(f"https://web.archive.org/cdx/search/cdx?{q}", "GET") as resp:
        rows = json.loads(resp.read().decode("utf-8") or "[]")
    caps = rows[1:] if rows and rows[0] and rows[0][0] == "timestamp" else rows
    matching = [c for c in caps if c[1] == sha1_b32 and c[2] == "200"]
    out = {"captures_before_cutoff": len(caps)}
    if matching:
        ts = matching[0][0]  # 最早而內容相同的存檔
        out.update(wayback_timestamp=ts, wayback_digest=matching[0][1], wayback_url=f"https://web.archive.org/web/{ts}/{url}")
    elif caps:
        out["latest_digest_before_cutoff"] = caps[-1][1]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--wayback-cutoff", help="14 位 YYYYMMDDhhmmss（UTC）；只接受此時間或之前的存檔")
    args = ap.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(args.list, encoding="utf-8-sig", newline="") as fh:
        items = list(csv.DictReader(fh))
    log_rows, code = [], 0
    for it in items:
        url, save_as = it["url"].strip(), it["save_as"].strip()
        if "result" in url.casefold():
            print(f"REFUSED {url}：網址含 result／results（防賽果污染）")
            code = 1
            continue
        head = {}
        try:
            with request(url, "HEAD") as r:
                head = {"status": r.status, **{k.lower(): v for k, v in r.headers.items()}}
        except Exception as exc:  # noqa: BLE001
            head = {"error": str(exc)}
        try:
            with request(url, "GET") as r:
                data = r.read()
                fetched = now_z()
                status = r.status
                hdrs = {k.lower(): v for k, v in r.headers.items()}
        except Exception as exc:  # noqa: BLE001
            print(f"FAILED {url}：{exc}")
            code = 1
            continue
        sha256 = hashlib.sha256(data).hexdigest()
        sha1 = base64.b32encode(hashlib.sha1(data).digest()).decode("ascii")
        target = out / save_as
        if target.exists():
            if hashlib.sha256(target.read_bytes()).hexdigest() == sha256:
                print(f"SAME {save_as}（內容相同，不重存；不新增擷取紀錄）")
                continue
            target = out / f"{target.stem}__{sha256[:8]}{target.suffix}"
        target.write_bytes(data)
        (out / f"{target.name}.headers.json").write_text(
            json.dumps({"url": url, "fetched_at": fetched, "head": head, "get": {"status": status, **hdrs}}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        wb = {}
        if args.wayback_cutoff:
            try:
                wb = wayback_lookup(url, args.wayback_cutoff, sha1)
            except Exception as exc:  # noqa: BLE001
                wb = {"error": str(exc)}
        notes = [it.get("purpose", "")]
        if wb and "wayback_timestamp" not in wb:
            notes.append(f"wayback: {json.dumps(wb, ensure_ascii=False)}")
        log_rows.append(
            {
                "file_name": target.name, "file_sha256": sha256, "file_sha1_b32": sha1, "method": "HTTP_GET", "url": url,
                "fetched_at": fetched, "http_status": status, "last_modified_raw": hdrs.get("last-modified", ""),
                "etag": hdrs.get("etag", ""), "content_type": hdrs.get("content-type", ""),
                "content_length": hdrs.get("content-length", ""), "wayback_timestamp": wb.get("wayback_timestamp", ""),
                "wayback_digest": wb.get("wayback_digest", ""), "wayback_url": wb.get("wayback_url", ""),
                "printed_issue_time": "", "printed_issue_locator": "", "user_record_time": "", "user_record_ref": "",
                "notes": "；".join(n for n in notes if n),
            }
        )
        print(f"SAVED {target.name} status={status} sha256={sha256[:12]} last_modified={hdrs.get('last-modified', '-')} fetched_at={fetched}")
    if log_rows:
        log = out / f"acquisition_log_{now_z().replace(':', '').replace('-', '')}.csv"
        with open(log, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=LOG_COLUMNS, lineterminator="\r\n")
            w.writeheader()
            w.writerows(log_rows)
        print(f"LOG {log}")
    return code


if __name__ == "__main__":
    sys.exit(main())
