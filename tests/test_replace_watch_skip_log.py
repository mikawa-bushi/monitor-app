"""置換のフォルダ監視が読み飛ばした行を、ファイル・行番号・理由つきでログに残す。

以前は ``imported items: 2 rows (skipped 2)`` だけで、どの行がなぜ読み飛ばされたかは
``import-csv`` と画面のアップロードにしか出なかった。
"""

from __future__ import annotations

import logging

import pytest

from monitor_app import MonitorConfig, TableDef
from monitor_app.db.engine import Database
from monitor_app.db.registry import TableRegistry
from monitor_app.services.importer import CsvImporter
from monitor_app.services.ingest_watcher import IngestWatcher

BAD_ITEMS = "id,price\n1,10\n2,abc\n3,30\n4,x1\n"
ITEMS_REASONS = [
    "items.csv 3行目: 'abc' を float に変換できません",
    "items.csv 5行目: 'x1' を float に変換できません",
]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(logging.getLogger("monitor_app"), "propagate", True)
    config = MonitorConfig(
        tables={
            "items": TableDef(columns={"id": "int", "price": "float"}),
            "tags": TableDef(columns={"id": "int", "name": "str"}),
        }
    )
    db = Database("sqlite://")
    registry = TableRegistry(config)
    registry.create_all(db)
    (tmp_path / "items.csv").write_text("id,price\n1,10\n", encoding="utf-8")
    (tmp_path / "tags.csv").write_text("id,name\n1,a\n", encoding="utf-8")
    watcher = IngestWatcher(
        CsvImporter(config, registry, db, tmp_path), 0.5, keep=False
    )
    watcher.setup()
    yield watcher, tmp_path
    db.dispose()


def _skip_warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "行目" in r.getMessage()
    ]


@pytest.mark.parametrize("also_change_tags", [False, True])
def test_each_skipped_row_is_logged_once_per_change(setup, caplog, also_change_tags):
    watcher, csv_dir = setup
    (csv_dir / "items.csv").write_text(BAD_ITEMS, encoding="utf-8")
    if also_change_tags:
        (csv_dir / "tags.csv").write_text("id,name\n1,a\n2,b\n", encoding="utf-8")

    with caplog.at_level(logging.INFO, logger="monitor_app"):
        watcher.poll_once()
        assert _skip_warnings(caplog) == ITEMS_REASONS
        caplog.clear()
        watcher.poll_once()
        assert _skip_warnings(caplog) == []
