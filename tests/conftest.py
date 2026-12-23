"""Fixtures compartidas de los tests de GrocerClaw."""
from __future__ import annotations

import contextlib
import io
import json

import pytest

from grocerclaw import db as db_mod
from grocerclaw.cli import main


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "grocerclaw.db"


@pytest.fixture
def conn(db_path):
    c = db_mod.open_db(db_path)
    yield c
    c.close()


class CliRunner:
    def __init__(self, db_path):
        self.db_path = str(db_path)

    def __call__(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["--db", self.db_path, *[str(a) for a in argv]])
        raw = buf.getvalue().strip()
        return code, json.loads(raw)


@pytest.fixture
def cli(db_path):
    return CliRunner(db_path)
