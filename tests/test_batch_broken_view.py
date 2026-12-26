"""SQL が失敗しているビューがある間の、一括取得とリアルタイム更新。

一括取得(トップページのグラフ)は、失敗したビューの名前を ``failed`` に並べ、ほかは返す。
DB そのものを使えないときは、ビューの数だけ待たされないよう、全体をすぐに失敗させる。
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from monitor_app import MonitorConfig, TableDef, ViewDef
from monitor_app.api.routers.views import _sse_event_stream
from monitor_app.main import create_app
from monitor_app.settings.runtime import AppSettings

CONFIG = MonitorConfig(
    tables={"t": TableDef(columns={"id": "int", "v": "str"}, primary_key="id")},
    views={
        "good": ViewDef(query="SELECT id, v FROM t"),
        "no_column": ViewDef(query="SELECT nope FROM t"),
        # 壊れた JSON の行があると、その行を取り出すときに失敗する
        "json": ViewDef(query="SELECT id, json_extract(v, '$.a') AS a FROM t"),
    },
)
BROKEN = '{"a": '


@pytest.fixture
def app(tmp_path):
    url = f"sqlite:///{(tmp_path / 'a.db').as_posix()}"
    settings = AppSettings(
        _env_file=None,
        database_url=url,
        sqlite_journal_mode="delete",  # 書き込みのロックが、読み取りも待たせる
        sqlite_busy_timeout_ms=20,
    )
    app = create_app(CONFIG, settings)
    app.state.registry.create_all(app.state.db)
    return app


@pytest.fixture
def client(app):
    client = TestClient(app, raise_server_exceptions=False)
    client.post("/api/ingest/t", json=[{"id": 1, "v": "{}"}, {"id": 2, "v": "{}"}])
    return client


def _batch(client, names: str, **headers):
    return client.get(f"/api/views/batch?names={names}", headers=headers)


def _set_json(client, value: str) -> None:
    row = {"id": 2, "v": value}
    assert client.post("/api/ingest/t?on_conflict=update", json=row).is_success


def test_a_broken_view_is_listed_and_the_others_are_returned(client):
    _set_json(client, BROKEN)
    res = _batch(client, "no_column,good,json,no_column,ghost")
    assert res.status_code == 200
    body = res.json()
    assert list(body["views"]) == ["good"]
    assert [row["id"] for row in body["views"]["good"]["data"]] == [1, 2]
    assert body["failed"] == ["no_column", "json"]


def test_the_etag_changes_when_a_view_fails_and_when_it_recovers(client):
    tags = [_batch(client, "good,json").headers["etag"]]
    for value, failed in ((BROKEN, ["json"]), ("{}", [])):
        _set_json(client, value)
        res = _batch(client, "good,json", **{"If-None-Match": tags[-1]})
        assert (res.status_code, res.json()["failed"]) == (200, failed)
        tags.append(res.headers["etag"])
        again = _batch(client, "good,json", **{"If-None-Match": tags[-1]})
        assert again.status_code == 304
    # 返すビューが同じでも、failed が違えば本文が違う
    assert (
        _batch(client, "ghost").headers["etag"]
        != (_batch(client, "no_column").headers["etag"])
    )


def test_a_failure_is_logged_once_until_the_view_works_again(client, caplog):
    """画面は数秒ごとに取得し直す。同じ失敗を毎回書くと、ログが 1 日で数百 MB になる。"""

    def errors_logged() -> list[logging.LogRecord]:
        caplog.clear()
        for _ in range(3):
            _batch(client, "good,json")
        return [r for r in caplog.records if r.levelno >= logging.ERROR]

    assert errors_logged() == []
    _set_json(client, BROKEN)
    (record,) = errors_logged()
    assert "'json'" in record.getMessage()
    assert "malformed JSON" in caplog.text  # 原因(DB のエラー)も残す
    assert errors_logged() == []
    _set_json(client, "{}")
    assert errors_logged() == []
    _set_json(client, BROKEN)
    assert len(errors_logged()) == 1


def test_the_first_rows_alone_are_not_a_recovery(client, caplog):
    """壊れた行が後ろにあれば、先頭の行だけ(表のカード)は取れる。全体の失敗は続いている。"""
    rows = [{"id": i, "v": "{}"} for i in range(3, 20)]
    client.post("/api/ingest/t", json=[*rows, {"id": 20, "v": BROKEN}])
    for _ in range(3):
        _set_json(client, "{}")  # どちらも、クエリからやり直す
        assert _batch(client, "json").json()["failed"] == ["json"]
        assert _batch(client, "json&head=json").json()["failed"] == []
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1


def test_a_stream_goes_on_while_the_view_fails(app, client, caplog):
    """切ると、開いている画面が数秒ごとにつなぎ直し、そのたびに ERROR がログに残る。"""
    values = ["{}", BROKEN, BROKEN, "{}"]  # 次の確認の前に入れるデータ

    async def is_disconnected():
        if not values:
            return True
        _set_json(client, values.pop(0))
        return False

    async def drive():
        services = app.state.services
        stream = _sse_event_stream(
            services.view_service, services.alert_engine, "json", 0.0, is_disconnected
        )
        return [event async for event in stream]

    first, failed, again = asyncio.run(drive())
    assert first == again and first["event"] == "message"
    assert failed == {"event": "failed", "data": "QUERY_EXECUTION_ERROR"}
    (record,) = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "'json'" in record.getMessage() and "malformed JSON" in caplog.text


def test_an_unreachable_database_fails_the_whole_request_at_once(app, client):
    attempts = []

    @event.listens_for(app.state.db.engine, "do_connect")
    def refuse(*_args):
        attempts.append(1)
        raise sqlite3.OperationalError("unable to open database file")

    app.state.services.view_cache.clear()
    app.state.db.engine.dispose()
    assert _batch(client, "good,json,no_column").status_code == 500
    assert len(attempts) == 1  # ビューの数だけ、接続の時間切れを待たない


def test_a_locked_database_fails_the_whole_request_at_once(app, client, tmp_path):
    queries = []
    event.listen(
        app.state.db.engine,
        "before_cursor_execute",
        lambda _c, _cur, sql, *_: queries.append(sql) if " FROM t" in sql else None,
    )
    app.state.services.view_cache.clear()
    writer = sqlite3.connect(tmp_path / "a.db", isolation_level=None)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        assert _batch(client, "good,json,no_column").status_code == 500
    finally:
        writer.close()
    assert len(queries) == 1  # ビューの数だけ、ロックの時間切れを待たない
