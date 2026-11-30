"""DuckDB 連線、migration（升級前自動備份）、只增寫入。

本模組只提供 INSERT；整個套件不含 UPDATE／DELETE／DROP／TRUNCATE（守衛測試會掃描）。
"""

from __future__ import annotations

import shutil
from datetime import datetime
from importlib import resources
from pathlib import Path

import duckdb

from racedeck import SCHEMA_VERSION
from racedeck.errors import RaceDeckError
from racedeck.hashing import sha256_bytes
from racedeck.timeutil import to_db, utc_now

MIGRATIONS: list[tuple[int, str]] = [(1, "001_init.sql")]


def _migration_sql(name: str) -> str:
    return resources.files("racedeck").joinpath("sql", name).read_text(encoding="utf-8")


def _current_version(con: duckdb.DuckDBPyConnection) -> int:
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "schema_migrations" not in tables:
        if tables:
            raise RaceDeckError("資料庫存在但沒有 schema_migrations 表：這不是 racedeck 資料庫，已停止（不會改動）")
        return 0
    row = con.execute("SELECT max(version) FROM schema_migrations").fetchone()
    return int(row[0] or 0)


def _apply(con: duckdb.DuckDBPyConnection, from_version: int) -> None:
    for version, name in MIGRATIONS:
        if version <= from_version:
            continue
        sql = _migration_sql(name)
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(sql)
            con.execute(
                "INSERT INTO schema_migrations VALUES (?, ?, ?)",
                [version, to_db(utc_now()), sha256_bytes(sql.encode("utf-8"))],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise


def open_db(db_path: Path) -> duckdb.DuckDBPyConnection:
    db_path = Path(db_path)
    latest = MIGRATIONS[-1][0]
    if db_path.exists():
        probe = duckdb.connect(str(db_path), read_only=True)
        try:
            version = _current_version(probe)
        finally:
            probe.close()
        if version > latest:
            raise RaceDeckError(
                f"資料庫 schema 版本 {version} 比程式支援的 {latest} 新；已停止（不會改動資料庫）"
            )
        if 0 < version < latest:
            backups = db_path.parent / "backups"
            backups.mkdir(parents=True, exist_ok=True)
            stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
            target = backups / f"{db_path.stem}_{stamp}_pre_v{latest:03d}{db_path.suffix}"
            if target.exists():
                raise RaceDeckError(f"備份檔已存在，不覆寫：{target}")
            shutil.copy2(db_path, target)
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    con.execute("SET threads TO 1")
    _apply(con, _current_version(con))
    if _current_version(con) != SCHEMA_VERSION:
        raise RaceDeckError("schema 版本不一致")
    return con


def insert_rows(con: duckdb.DuckDBPyConnection, table: str, rows: list[dict]) -> int:
    if not rows:
        return 0
    cols = list(rows[0].keys())
    for r in rows:
        if list(r.keys()) != cols:
            raise RaceDeckError(f"內部錯誤：{table} 列欄位不一致")
    placeholders = ", ".join("?" for _ in cols)
    sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
    con.executemany(sql, [[_db_value(r[c]) for c in cols] for r in rows])
    return len(rows)


def _db_value(v: object) -> object:
    if isinstance(v, datetime):
        return to_db(v)
    return v


def fetch_dicts(con: duckdb.DuckDBPyConnection, sql: str, params: list | tuple = ()) -> list[dict]:
    cur = con.execute(sql, list(params))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def count_rows(con: duckdb.DuckDBPyConnection) -> dict[str, int]:
    tables = [
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='main' ORDER BY table_name"
        ).fetchall()
    ]
    return {t: int(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]) for t in tables}
