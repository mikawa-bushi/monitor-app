"""非同期/バックグラウンド系のテスト。

対象: AlertScheduler / IngestWatcher の asyncio ループ・start/stop、
AlertEngine の非同期通知ワーカー(#14)、views の SSE ストリーム。

pytest-asyncio は導入していないため、ループ系は ``asyncio.run`` でドライブし、
インターバルを小さく上書きして数 tick 回してから停止する。
"""

from __future__ import annotations

import asyncio
import http.client
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from monitor_app import AlertRule, MonitorConfig, TableDef, ViewDef
from monitor_app.api.deps import get_view_service
from monitor_app.api.routers import views as views_router
from monitor_app.api.routers.views import _sse_event_stream
from monitor_app.db.engine import Database
from monitor_app.db.registry import TableRegistry
from monitor_app.main import create_app
from monitor_app.services.alert_scheduler import AlertScheduler
from monitor_app.services.alert_service import AlertEngine
from monitor_app.services.importer import CsvImporter
from monitor_app.services.ingest_watcher import IngestWatcher
from monitor_app.settings.runtime import AppSettings


def _wait_until(pred, timeout: float = 2.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(interval)
    return pred()


# ===========================================================================
# AlertScheduler
# ===========================================================================
class _FakeEngine:
    def __init__(self, views):
        self._views = views
        self.evaluated = []

    def alert_views(self):
        return self._views

    def evaluate_view(self, name, rows):
        self.evaluated.append(name)

    def note_unreadable(self, name):
        pass


class _CountingViewService:
    def __init__(self):
        self.calls = 0

    def get_view(self, name, **kw):
        self.calls += 1
        return {"data": []}


class _BoomViewService:
    def get_view(self, name, **kw):
        raise RuntimeError("boom")


def test_scheduler_run_once_swallows_view_error():
    # 1 ビューの評価失敗で run_once が落ちない(#13)。
    sched = AlertScheduler(_FakeEngine(["v"]), _BoomViewService(), 1.0)
    sched.run_once()  # 例外が外に漏れない


def test_scheduler_run_loop_fires_and_stops():
    engine = _FakeEngine(["v1"])
    svc = _CountingViewService()
    sched = AlertScheduler(engine, svc, 1.0)
    sched.interval = 0.05  # クランプ(>=1.0)を上書きして高速化

    async def go():
        sched.start()
        await asyncio.sleep(0.25)
        await sched.stop()

    asyncio.run(go())
    assert svc.calls >= 1  # バックグラウンドループが評価を駆動した
    assert engine.evaluated  # evaluate_view が呼ばれた
    assert sched._task is None  # stop で片付いた


def test_scheduler_stop_without_start_is_noop():
    sched = AlertScheduler(_FakeEngine([]), _CountingViewService(), 1.0)
    asyncio.run(sched.stop())  # _task が None でも例外なし


# ===========================================================================
# IngestWatcher
# ===========================================================================
def _ingest_env(tmp_path):
    config = MonitorConfig(
        tables={
            "events": TableDef(columns={"id": "int", "name": "str"}, primary_key="id")
        },
    )
    db = Database(f"sqlite:///{tmp_path / 'app.db'}")
    registry = TableRegistry(config)
    registry.create_all(db)
    return config, db, registry


def test_watcher_init_row_counts(tmp_path):
    config, db, registry = _ingest_env(tmp_path)
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    (csv_dir / "events.csv").write_text("id,name\n1,a\n2,b\n3,c\n")
    importer = CsvImporter(config, registry, db, csv_dir)

    watcher = IngestWatcher(importer, interval=1.0, keep=True)
    watcher._init_row_counts()
    # 起動時の有効行数がカーソル初期値になる(起動後の最初の変更で再取込しない — #9)。
    assert watcher._row_counts["events"] == 3


def test_watcher_run_loop_polls_and_stops(tmp_path):
    config, db, registry = _ingest_env(tmp_path)
    csv_dir = tmp_path / "csv"
    csv_dir.mkdir()
    (csv_dir / "events.csv").write_text("id,name\n1,a\n")
    importer = CsvImporter(config, registry, db, csv_dir)

    watcher = IngestWatcher(importer, interval=1.0, keep=False)
    watcher.interval = 0.05
    calls = []
    watcher.poll_once = lambda **kw: calls.append(1) or []  # poll をスパイ

    async def go():
        watcher.start()
        await asyncio.sleep(0.25)
        await watcher.stop()

    asyncio.run(go())
    assert len(calls) >= 1  # ループが poll_once を回した
    assert watcher._task is None


# ===========================================================================
# AlertEngine 非同期通知ワーカー(#14)
# ===========================================================================
class _RecordingNotifier:
    def __init__(self):
        self.sent = []

    def send(self, subject, body, level):
        self.sent.append((subject, body, level))


def _alert_config():
    return MonitorConfig(
        tables={"t": TableDef(columns={"id": "int", "x": "float"}, primary_key="id")},
        views={"v": ViewDef(query="SELECT 1 AS id, 1.0 AS x")},
        alerts=[
            AlertRule(
                view="v",
                column="x",
                op=">",
                value=0,
                level="critical",
                message="x が大きすぎます",
                notify=["fake"],
            )
        ],
    )


def test_async_notify_worker_dispatches():
    engine = AlertEngine(_alert_config(), AppSettings())
    rec = _RecordingNotifier()
    engine._notifiers = {"fake": rec}
    engine._use_async_notify = True  # 非同期ワーカー経路を強制(console 以外想定)

    try:
        # 違反(x=5 > 0)で発火 → 通知はキュー経由でワーカースレッドが送る。
        engine.evaluate_view("v", [{"x": 5.0}])
        assert _wait_until(lambda: len(rec.sent) >= 1)
        subject, _body, level = rec.sent[0]
        assert "異常検知" in subject
        assert level == "critical"
    finally:
        engine._notify_queue.put(None)  # ワーカースレッドを停止


def test_evaluate_rule_skips_none_and_nonnumeric():
    # None・非数値・対象列なしの行はスキップされ、違反 0 件=発火しない。
    engine = AlertEngine(_alert_config(), AppSettings())
    engine.evaluate_view("v", [{"x": None}, {"x": "abc"}, {"id": 1}])
    assert engine.active_alerts() == []


# ===========================================================================
# views: SSE ストリーム + batch
# ===========================================================================
def _view_app(**options):
    config = MonitorConfig(
        tables={"t": TableDef(columns=["id", "v"], primary_key="id")},
        views={"v1": ViewDef(query="SELECT 1 AS id, 2 AS v", title="v1")},
        **options,
    )
    return create_app(config, AppSettings(database_url="sqlite:///:memory:"))


def test_sse_event_stream_yields_then_stops():
    # SSE ジェネレータを直接駆動(HTTP ストリームはハングし得るため)。
    # is_disconnected を [False, False, True] にして 2 周回し 3 周目で停止する。
    app = _view_app()
    svc = app.state.view_service
    engine = app.state.alert_engine
    flags = [False, False, True]

    async def is_disconnected():
        return flags.pop(0)

    async def drive():
        return [
            ev
            async for ev in _sse_event_stream(svc, engine, "v1", 0.0, is_disconnected)
        ]

    events = asyncio.run(drive())
    # 初回のみ yield(2 周目は同一ハッシュで差分なし=送信しない)。
    assert len(events) == 1
    assert events[0]["event"] == "message"
    assert '"alerts"' in events[0]["data"]


@pytest.fixture
def loop():
    """monitor-app を組み込んだプログラムのイベントループ。別のスレッドで動かす。"""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(10)
    loop.close()


@contextmanager
def _embedded_server(app, loop):
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    stopped = asyncio.run_coroutine_threadsafe(server.serve(), loop)
    assert _wait_until(lambda: server.started, 10)
    try:
        yield server, server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        stopped.result(10)  # 止まらなければ TimeoutError


def _open_stream(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", "/api/views/v1/stream")
    return conn.getresponse()


@pytest.mark.parametrize("stop", ["should_exit", "handle_exit"])
def test_streams_end_when_an_embedding_program_stops_the_server(stop, loop):
    """停止が始まったら、次の確認(ここでは 60 秒後)を待たずに配信を終える。"""
    app = _view_app(refresh_interval_ms=60_000)
    with _embedded_server(app, loop) as (server, port):
        response = _open_stream(port)
        assert response.readline() == b"event: message\n"
        if stop == "should_exit":
            server.should_exit = True
        else:
            server.handle_exit(signal.SIGTERM, None)
        response.read()  # 途中で切れた応答なら IncompleteRead、終わらなければ時間切れ


def test_streams_work_on_a_server_started_after_another_one_stopped(loop):
    for _ in range(2):
        with _embedded_server(_view_app(), loop) as (_server, port):
            assert _open_stream(port).readline() == b"event: message\n"


def test_streams_end_with_their_server_when_the_loop_runs_others_too(loop):
    app = _view_app(refresh_interval_ms=60_000)
    a, b, c, d = (_embedded_server(FastAPI(), loop) for _ in range(4))
    with a, b, _embedded_server(app, loop) as (server, port), c, d:
        response = _open_stream(port)
        assert response.readline() == b"event: message\n"
        server.should_exit = True
        response.read()


def test_a_stream_sharing_a_slow_query_ends_when_the_server_stops(loop):
    """ほかの画面が始めた SQL を待つ配信は、その SQL が終わるのを待たずに終わる。"""
    app = _view_app()
    service = app.state.view_service
    compute, started, release = (
        service._compute_snapshot,
        threading.Event(),
        threading.Event(),
    )

    def slow(*args):
        started.set()
        release.wait(20)
        return compute(*args)

    service._compute_snapshot = slow
    with ThreadPoolExecutor(2) as pool, _embedded_server(app, loop) as (server, port):
        try:
            first = pool.submit(lambda: _open_stream(port).read())
            assert started.wait(10)
            second = pool.submit(lambda: _open_stream(port).read())
            assert _wait_until(lambda: service.cache.stats["waits"], 10)
            server.should_exit = True
            second.result(5)
        finally:
            release.set()
        first.result()


def test_a_stream_waiting_for_its_turn_starts_no_query_once_the_server_stops(
    monkeypatch, loop
):
    app = _view_app()
    requests, started, release = [], [], threading.Event()

    class SlowService:
        def __init__(self):
            requests.append(self)

        def get_snapshot(self, name):
            started.append(name)
            release.wait(10)
            return app.state.view_service.get_snapshot(name)

    monkeypatch.setattr(views_router, "SSE_THREADS", 1)
    app.dependency_overrides[get_view_service] = SlowService
    with ThreadPoolExecutor(2) as pool, _embedded_server(app, loop) as (server, port):
        streams = [pool.submit(lambda: _open_stream(port).read()) for _ in range(2)]
        assert _wait_until(lambda: started and len(requests) == 2, 10)
        time.sleep(0.3)  # もう 1 本が、枠が空くのを待ち始めるまで
        server.should_exit = True
        assert _wait_until(lambda: not server.servers[0].is_serving(), 10)
        release.set()
        for stream in streams:
            stream.result()
    assert started == ["v1"]


def test_batch_skips_empty_names():
    with TestClient(_view_app()) as client:
        res = client.get("/api/views/batch?names=v1,,v1")
        assert res.status_code == 200
        views = res.json()["views"]
        assert "v1" in views  # 空セグメントは無視され、v1 は返る
