from __future__ import annotations

import contextlib
import hashlib
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))

import synth  # noqa: E402

from racedeck.cli import main  # noqa: E402

CONFIG = REPO / "config"


def run_cli(root: Path, *args: str) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(["--root", str(root), "--config", str(CONFIG), *args])
    return code, buf.getvalue()


def sha_tree(d: Path) -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(d).iterdir()) if p.is_file()}


def field(output: str, key: str) -> str | None:
    for tok in output.split():
        if tok.startswith(key + "="):
            return tok.split("=", 1)[1]
    return None


@pytest.fixture(scope="session")
def dataset(tmp_path_factory):
    return synth.write_dataset(tmp_path_factory.mktemp("synthetic"))


@pytest.fixture
def root(tmp_path):
    return tmp_path / "root"


@pytest.fixture
def cli():
    return run_cli


def import_v1(root: Path, ds) -> str:
    code, out = run_cli(root, "import", "--batch", str(ds.path("plan_v1")))
    assert code == 0, out
    return out


def import_v2(root: Path, ds) -> str:
    code, out = run_cli(root, "import", "--batch", str(ds.path("plan_v2")))
    assert code == 0, out
    return out


def snapshot(root: Path, as_of: str = synth.AS_OF_1, expect: int = 0) -> tuple[str, str]:
    code, out = run_cli(root, "snapshot", "--meeting", synth.MEETING, "--as-of", as_of)
    assert code == expect, out
    return field(out, "snapshot"), out
