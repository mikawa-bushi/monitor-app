"""現地時刻に直すと 1〜9999 年を外れる日時(極端なタイムゾーンのずれ)。

``9999-12-31T23:59:59-23:00`` などは日時として読めるが、現地時刻へ直すと範囲を超える。
ほかの変換できない値と同じく、API は 422、取り込み(CSV・アップロード・フォルダ監視・
ソース)はその行を読み飛ばして警告し、``check --data`` はその値を報告する
(以前は OverflowError で 500・トレースバック・取り込みの再試行の繰り返しになっていた)。
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from cli_runner import CliRunner
from contract import helpers
from fastapi.testclient import TestClient

from monitor_app import MonitorConfig, TableDef
from monitor_app.cli import app as cli_app
from monitor_app.db.engine import Database
from monitor_app.db.registry import TableRegistry
from monitor_app.main import create_app
from monitor_app.services.coercion import CoercionError, coerce
from monitor_app.services.importer import CsvImporter
from monitor_app.services.ingest_watcher import IngestWatcher
from monitor_app.services.rows import converter_for
from monitor_app.settings.runtime import AppSettings

#: どの地域の現地時刻に直しても 9999 年を超える日時。
OVER = "9999-12-31T23:59:59-23:00"
#: どの地域の現地時刻に直しても 1 年より前になる日時。
UNDER = "0001-01-01T00:00:00+23:00"
GOOD = "2026-01-01T00:00:00"
CSV = f"id,ts\n1,{GOOD}\n2,{OVER}\n3,{GOOD}\n"
WARNING = f"3行目: '{OVER}' を datetime に変換できません"

CONFIG_PY = """\
from monitor_app import MonitorConfig, SourceDef, TableDef
config = MonitorConfig(
    tables={
        "ev": TableDef(columns={"id": "int", "ts": "datetime"}, primary_key="id"),
        "jl": TableDef(columns={"id": "int", "ts": "datetime"}, primary_key="id"),
        "js": TableDef(columns={"id": "int", "ts": "datetime"}, primary_key="id"),
    },
    sources={
        "jl_src": SourceDef(kind="jsonl", path="jl.jsonl", table="jl", mode="append"),
        "js_src": SourceDef(kind="json", path="js.json", table="js", mode="replace"),
    },
)
"""


def _config() -> MonitorConfig:
    return MonitorConfig(
        tables={
            "ev": TableDef(columns={"id": "int", "ts": "datetime"}, primary_key="id")
        }
    )


@pytest.mark.parametrize("text", [OVER, UNDER, f" {OVER} ", OVER.replace("-", "/", 2)])
def test_every_conversion_path_calls_it_a_conversion_error(text):
    with pytest.raises(CoercionError, match="を datetime に変換できません"):
        coerce(text, "datetime")
    with pytest.raises(CoercionError, match="を datetime に変換できません"):
        converter_for("datetime")(text)  # CSV 取り込みの速い経路


@pytest.fixture
def project(tmp_path, monkeypatch):
    helpers.isolate_from_host(monkeypatch, tmp_path)
    (tmp_path / "config.py").write_text(CONFIG_PY, encoding="utf-8")
    (tmp_path / "csv").mkdir()
    (tmp_path / "csv" / "ev.csv").write_text(CSV, encoding="utf-8")
    (tmp_path / "jl.jsonl").write_text(
        f'{{"id":1,"ts":"{GOOD}"}}\n{{"id":2,"ts":"{OVER}"}}\n{{"id":3,"ts":"{GOOD}"}}\n',
        encoding="utf-8",
    )
    (tmp_path / "js.json").write_text(
        f'[{{"id":1,"ts":"{GOOD}"}},{{"id":2,"ts":"{OVER}"}},{{"id":3,"ts":"{GOOD}"}}]',
        encoding="utf-8",
    )
    db_path = tmp_path / "app.db"
    monkeypatch.setenv("MONITOR_DATABASE_URL", helpers.sqlite_url(db_path))
    monkeypatch.chdir(tmp_path)
    return db_path


def _ids(db_path, table: str) -> list[int]:
    return [r[0] for r in helpers.query(db_path, f"SELECT id FROM {table} ORDER BY id")]


def test_import_csv_skips_the_row_and_warns(project):
    result = CliRunner().invoke(cli_app, ["import-csv"])
    assert result.exit_code == 0, result.output
    assert "Traceback" not in result.output
    assert f"ev.csv {WARNING}" in result.output
    assert _ids(project, "ev") == [1, 3]


def test_check_data_reports_the_value(project):
    result = CliRunner().invoke(cli_app, ["check", "--data"])
    assert "最後まで実行できませんでした" not in result.output
    assert (
        f"datetime へ変換できない値があり、その行は取り込まれません(例: 3 行目 '{OVER}')"
        in (result.output)
    )


def test_json_and_jsonl_sources_skip_the_row(project):
    result = CliRunner().invoke(cli_app, ["sync-sources"])
    assert result.exit_code == 0, result.output
    assert _ids(project, "jl") == [1, 3]
    assert _ids(project, "js") == [1, 3]


def test_the_folder_watcher_imports_the_other_rows_without_retrying(tmp_path):
    config = _config()
    db = Database(helpers.sqlite_url(tmp_path / "app.db"))
    registry = TableRegistry(config)
    registry.create_all(db)
    (tmp_path / "csv").mkdir()
    (tmp_path / "csv" / "ev.csv").write_text(CSV, encoding="utf-8")
    watcher = IngestWatcher(
        CsvImporter(config, registry, db, tmp_path / "csv"), 1.0, keep=False
    )
    try:
        assert watcher.poll_once() == ["ev"]
        assert watcher.poll_once() == []  # 失敗として次の確認で取り込み直さない
        assert _ids(tmp_path / "app.db", "ev") == [1, 3]
    finally:
        db.dispose()


@pytest.fixture
def client():
    return TestClient(
        create_app(_config(), AppSettings(database_url="sqlite://")),
        raise_server_exceptions=False,
    )


def test_upload_skips_the_row_and_reports_it(client):
    res = client.post(
        "/api/upload/ev", files={"file": ("data.csv", CSV.encode(), "text/csv")}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["inserted"], body["skipped"]) == (2, 1)
    assert body["warnings"] == [f"data.csv {WARNING}"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/tables/ev", {"id": 9, "ts": OVER}),
        ("/api/ingest/ev", [{"id": 9, "ts": OVER}]),
    ],
)
def test_api_writes_answer_invalid_payload(client, path, body):
    res = client.post(path, json=body)
    assert res.status_code == 422, res.text
    assert res.json()["detail"]["code"] == "INVALID_PAYLOAD"


def test_a_stored_value_another_tool_wrote_is_listed_as_text(tmp_path):
    """SQLite に別のツールが書いた値は、読めなければ文字列のまま返す(一覧を 500 にしない)。"""
    db_path = tmp_path / "app.db"
    client = TestClient(
        create_app(_config(), AppSettings(database_url=helpers.sqlite_url(db_path))),
        raise_server_exceptions=False,
    )
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("INSERT INTO ev (id, ts) VALUES (1, ?)", (OVER,))
    res = client.get("/api/tables/ev")
    assert res.status_code == 200, res.text
    assert res.json()["data"] == [{"id": 1, "ts": OVER}]
