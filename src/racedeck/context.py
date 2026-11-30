"""執行環境：資料根、設定、資料庫連線、run_id。"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import duckdb

from racedeck import __version__
from racedeck.config import Config, load_config
from racedeck.db import insert_rows, open_db
from racedeck.hashing import code_fingerprint
from racedeck.timeutil import to_db, utc_now


@dataclass
class Paths:
    root: Path

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def db(self) -> Path:
        return self.data / "db" / "racedeck.duckdb"

    @property
    def archive(self) -> Path:
        return self.data / "archive"

    @property
    def snapshots(self) -> Path:
        return self.data / "snapshots"

    @property
    def out(self) -> Path:
        return self.root / "out"

    @property
    def diagnostics(self) -> Path:
        return self.out / "diagnostics"

    @property
    def reports(self) -> Path:
        return self.out / "reports"

    @property
    def validation(self) -> Path:
        return self.out / "validation"

    @property
    def import_errors(self) -> Path:
        return self.out / "import_errors"

    def rel(self, p: Path) -> str:
        try:
            return Path(p).resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return Path(p).as_posix()


@dataclass
class AppContext:
    paths: Paths
    cfg: Config
    con: duckdb.DuckDBPyConnection
    run_id: str
    started_at: datetime
    code: dict = field(default_factory=dict)

    @property
    def now(self) -> datetime:
        return self.started_at

    def log_run(self, command: str, args: dict, outcome: str, exit_code: int, detail: dict | None = None) -> None:
        insert_rows(
            self.con,
            "run_log",
            [
                {
                    "run_id": self.run_id,
                    "command": command,
                    "args_json": json.dumps(args, sort_keys=True, ensure_ascii=False, default=str),
                    "started_at_utc": to_db(self.started_at),
                    "finished_at_utc": to_db(utc_now()),
                    "outcome": outcome,
                    "exit_code": exit_code,
                    "code_version": __version__,
                    "code_fingerprint": self.code["fingerprint"],
                    "detail_json": json.dumps(detail or {}, sort_keys=True, ensure_ascii=False, default=str),
                }
            ],
        )

    def close(self) -> None:
        self.con.close()


def new_run_id(now: datetime) -> str:
    return f"run_{now.strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(3)}"


def open_context(root: Path, config_dir: Path, db_path: Path | None = None) -> AppContext:
    paths = Paths(Path(root))
    cfg = load_config(config_dir)
    con = open_db(db_path or paths.db)
    now = utc_now()
    return AppContext(paths=paths, cfg=cfg, con=con, run_id=new_run_id(now), started_at=now, code=code_fingerprint())
