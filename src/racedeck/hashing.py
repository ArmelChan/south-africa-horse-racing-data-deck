"""雜湊、內容指紋、規範化列序列及程式指紋。"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import duckdb

from racedeck.timeutil import iso_z

_PKG_DIR = Path(__file__).resolve().parent


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha1_b32_bytes(data: bytes) -> str:
    """Wayback CDX 的 digest 格式（SHA-1，base32）。"""
    return base64.b32encode(hashlib.sha1(data).digest()).decode("ascii")


def short_hash(*parts: object, n: int = 12) -> str:
    joined = "\x1f".join("\x00" if p is None else str(p) for p in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:n]


def _json_default(obj: object) -> object:
    if isinstance(obj, Decimal):
        return canon_value(obj)
    if isinstance(obj, datetime):
        return iso_z(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, (set, frozenset)):
        return sorted(obj)
    raise TypeError(f"不能序列化：{type(obj)!r}")


def canonical_json(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=_json_default)


def canon_value(v: object) -> str:
    """規範化單一值；NULL、數值、時間都有固定格式。"""
    if v is None:
        return "\\N"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, Decimal):
        if v == 0:
            return "0"
        s = format(v.normalize(), "f")
        return s
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, datetime):
        return iso_z(v)
    if isinstance(v, date):
        return v.isoformat()
    s = str(v)
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def table_hash(columns: list[str], rows: list[tuple]) -> str:
    h = hashlib.sha256()
    h.update(("\t".join(columns) + "\n").encode("utf-8"))
    for row in rows:
        h.update(("\t".join(canon_value(v) for v in row) + "\n").encode("utf-8"))
    return h.hexdigest()


def code_fingerprint() -> dict:
    """原始碼（LF 正規化）＋ DuckDB 版本＋ Python 主次版本。"""
    h = hashlib.sha256()
    files = sorted(
        p for p in _PKG_DIR.rglob("*") if p.suffix in {".py", ".sql"} and "__pycache__" not in p.parts
    )
    for p in files:
        rel = p.relative_to(_PKG_DIR).as_posix()
        data = p.read_bytes().replace(b"\r\n", b"\n")
        h.update(rel.encode("utf-8") + b"\x00" + data + b"\x00")
    files_hash = h.hexdigest()
    py = f"{sys.version_info.major}.{sys.version_info.minor}"
    material = canonical_json({"files": files_hash, "duckdb": duckdb.__version__, "python": py})
    return {
        "fingerprint": hashlib.sha256(material.encode("utf-8")).hexdigest(),
        "files_hash": files_hash,
        "duckdb_version": duckdb.__version__,
        "python": py,
    }
