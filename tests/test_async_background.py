"""非同期/バックグラウンド系のテスト。

対象: AlertScheduler / IngestWatcher の asyncio ループ・start/stop、
AlertEngine の非同期通知ワーカー(#14)、views の SSE ストリーム。

pytest-asyncio は導入していないため、ループ系は ``asyncio.run`` でドライブし、
インターバルを小さく上書きして数 tick 回してから停止する。
"""

from __future__ import annotations

import asyncio
import functools
import http.client
import logging
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, closing, contextmanager

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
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
def _view_app(query="SELECT 1 AS id, 2 AS v", **options):
    config = MonitorConfig(
        tables={"t": TableDef(columns=["id", "v"], primary_key="id")},
        views={"v1": ViewDef(query=query, title="v1")},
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
def _embedded_server(app, loop, serve=uvicorn.Server.serve, **options):
    config = uvicorn.Config(app, port=0, log_level="warning", **options)
    server = uvicorn.Server(config)
    stopped = asyncio.run_coroutine_threadsafe(serve(server), loop)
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


def _read_messages(response, count):
    while count:
        line = response.readline()
        assert line, "配信が終わった"
        count -= line == b"event: message\r\n"


@pytest.mark.parametrize("stop", ["should_exit", "handle_exit"])
def test_streams_end_when_an_embedding_program_stops_the_server(stop, loop):
    """停止が始まったら、次の確認(ここでは 60 秒後)を待たずに配信を終える。"""
    app = _view_app(refresh_interval_ms=60_000)
    with _embedded_server(app, loop) as (server, port):
        response = _open_stream(port)
        assert response.readline() == b"event: message\r\n"
        if stop == "should_exit":
            server.should_exit = True
        else:
            server.handle_exit(signal.SIGTERM, None)
        response.read()  # 途中で切れた応答なら IncompleteRead、終わらなければ時間切れ


def test_streams_work_on_a_server_started_after_another_one_stopped(loop):
    for _ in range(2):
        with _embedded_server(_view_app(), loop) as (_server, port):
            assert _open_stream(port).readline() == b"event: message\r\n"


def test_streams_end_with_their_server_when_the_loop_runs_others_too(loop):
    app = _view_app(refresh_interval_ms=60_000)
    a, b, c, d = (_embedded_server(FastAPI(), loop) for _ in range(4))
    with a, b, _embedded_server(app, loop) as (server, port), c, d:
        response = _open_stream(port)
        assert response.readline() == b"event: message\r\n"
        server.should_exit = True
        response.read()


def test_streams_end_when_the_program_awaits_the_server_through_an_object(loop):
    """コンパイルしたプログラムと同じく、タスクのコルーチンからは Server をたどれない。"""

    class Running:
        def __init__(self, server):
            self.server = server

        def __await__(self):
            return self.server.serve().__await__()

    async def serve(server):
        await Running(server)

    with _embedded_server(_view_app(), loop, serve) as (server, port):
        page = _open_stream(port)
        _read_messages(page, 1)
        server.should_exit = True
        page.read()


def test_streams_end_when_a_middleware_replaces_the_state(loop):
    """ログインした人を ``scope["state"]`` に入れるミドルウェアなど。"""

    class Login:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            await self.app({**scope, "state": {"user": "guest"}}, receive, send)

    app = _view_app()
    app.add_middleware(Login)
    with _embedded_server(app, loop) as (server, port):
        page = _open_stream(port)
        _read_messages(page, 1)
        server.should_exit = True
        page.read()


def test_streams_belong_to_the_server_that_took_the_request_not_to_the_one_around_it(
    loop,
):
    """待ち受けを自分で始める Server を、ほかの uvicorn の lifespan の中で動かすプログラム。"""

    class OwnSocket(uvicorn.Server):
        async def startup(self, sockets=None):
            await self.lifespan.startup()
            protocol = functools.partial(
                self.config.http_protocol_class,
                config=self.config,
                server_state=self.server_state,
                app_state=self.lifespan.state,
            )
            make = asyncio.get_running_loop().create_server
            self.servers = [await make(protocol, "127.0.0.1", 0)]
            self.started = True

    inner = OwnSocket(uvicorn.Config(_view_app(), log_level="warning"))

    @asynccontextmanager
    async def lifespan(app):
        running = asyncio.create_task(inner.serve())
        yield
        await running

    with _embedded_server(FastAPI(lifespan=lifespan), loop):
        assert _wait_until(lambda: inner.started, 10)
        page = _open_stream(inner.servers[0].sockets[0].getsockname()[1])
        _read_messages(page, 1)
        inner.should_exit = True
        page.read()


def test_streams_end_when_the_server_reaches_its_request_limit(loop):
    with _embedded_server(_view_app(), loop, limit_max_requests=1) as (_server, port):
        page = _open_stream(port)
        _read_messages(page, 1)
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
            conn.request("GET", "/api/health")
            assert conn.getresponse().status == 200
        page.read()


def test_streams_that_waited_for_the_server_to_start_end_with_it(loop):
    """gunicorn の再起動では、待ち受けを始める前から、開いている画面の接続が並ぶ。"""
    sockets = [socket.create_server(("127.0.0.1", 0)) for _ in range(8)]
    pages = [http.client.HTTPConnection(*s.getsockname(), timeout=10) for s in sockets]
    for page in pages:
        page.request("GET", "/api/views/v1/stream")
    server = uvicorn.Server(uvicorn.Config(_view_app(), log_level="warning"))
    stopped = asyncio.run_coroutine_threadsafe(server.serve(sockets), loop)
    responses = [page.getresponse() for page in pages]
    for response in responses:
        _read_messages(response, 1)
    server.should_exit = True
    stopped.result(10)


def test_streams_end_when_a_running_server_imports_monitor_app(tmp_path):
    code = """
import asyncio, contextlib, uvicorn
from fastapi import FastAPI

@contextlib.asynccontextmanager
async def lifespan(app):
    from monitor_app import MonitorConfig, TableDef, ViewDef
    from monitor_app.main import create_app
    app.mount("/monitor", create_app(MonitorConfig(
        tables={"t": TableDef(columns=["id"], primary_key="id")},
        views={"v1": ViewDef(query="SELECT 1 AS id")},
    )))
    yield

async def main():
    server = uvicorn.Server(uvicorn.Config(FastAPI(lifespan=lifespan), port=0))
    stopped = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    address = server.servers[0].sockets[0].getsockname()
    reader, writer = await asyncio.open_connection(*address)
    writer.write(
        b"GET /monitor/api/views/v1/stream HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\n\\r\\n"
    )
    await asyncio.wait_for(reader.readuntil(b"event: message"), 10)
    server.should_exit = True
    await asyncio.wait_for(stopped, 10)

asyncio.run(main())
"""
    subprocess.run([sys.executable, "-c", code], cwd=tmp_path, timeout=60, check=True)


def test_a_stream_starts_while_another_server_in_the_loop_is_starting(loop):
    ready = asyncio.Event()

    @asynccontextmanager
    async def slow_start(app):
        await ready.wait()
        yield

    slow_app = FastAPI(lifespan=slow_start)
    other = uvicorn.Server(uvicorn.Config(slow_app, port=0, log_level="warning"))
    with _embedded_server(_view_app(), loop) as (_server, port):
        stopped = asyncio.run_coroutine_threadsafe(other.serve(), loop)
        assert _wait_until(lambda: hasattr(other, "lifespan"), 10)
        assert _open_stream(port).readline() == b"event: message\r\n"
        other.should_exit = True
        loop.call_soon_threadsafe(ready.set)
        stopped.result(10)


def test_streams_go_on_while_another_server_in_the_loop_is_stopping(loop):
    """もう一方は、ダウンロードが終わるのを待っていて止まれない。"""
    downloads = FastAPI()

    @downloads.get("/")
    async def download():
        async def endless():
            while True:
                yield b"."
                await asyncio.sleep(0.1)

        return StreamingResponse(endless())

    app = _view_app("SELECT random() AS id, 2 AS v", refresh_interval_ms=250)
    with (
        _embedded_server(downloads, loop) as (other, other_port),
        _embedded_server(app, loop) as (_server, port),
        closing(http.client.HTTPConnection("127.0.0.1", other_port, timeout=10)) as pc,
    ):
        page = _open_stream(port)
        _read_messages(page, 1)
        pc.request("GET", "/")
        assert pc.getresponse().read(1) == b"."
        other.should_exit = True
        assert _wait_until(lambda: not other.servers[0].is_serving(), 10)
        _read_messages(page, 3)
        _read_messages(_open_stream(port), 1)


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


def test_a_page_that_stopped_reading_leaves_no_error_when_it_goes(
    caplog, monkeypatch, loop
):
    """スリープした PC の画面。送れない更新がたまった後で、接続が切れる。"""
    monkeypatch.setenv("MONITOR_VIEW_CACHE_TTL_MS", "0")
    query = "SELECT random() AS id, hex(zeroblob(1000000)) AS v"
    app = _view_app(query, refresh_interval_ms=250)
    monkeypatch.setattr(logging.getLogger("uvicorn"), "propagate", True)
    with _embedded_server(app, loop, log_config=None) as (server, port):
        asleep = socket.create_connection(("127.0.0.1", port))
        asleep.sendall(b"GET /api/views/v1/stream HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        awake = _open_stream(port)
        _read_messages(awake, 8)
        asleep.close()
        assert _wait_until(lambda: len(server.server_state.connections) == 1, 10)
        _read_messages(awake, 1)
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


def test_nothing_is_sent_after_the_end_of_a_stream(caplog, monkeypatch, loop):
    """受け取りの止まっていた画面が、また読み始めたとき。たまっていた最後のイベントの後に
    ``: ping`` を送ると、uvicorn がエラーにする。"""
    app = _view_app(
        "SELECT 1 AS id, hex(zeroblob(10000000)) AS v", refresh_interval_ms=250
    )
    monkeypatch.setattr(views_router, "_PING_INTERVAL", 1.5)
    monkeypatch.setattr(logging.getLogger("uvicorn"), "propagate", True)
    with _embedded_server(app, loop, log_config=None) as (_server, port):
        page = _open_stream(port)
        _read_messages(page, 1)
        app.state.services.config_revision = "changed"
        time.sleep(2)  # reload と ping が、この順に送信を待つ
        assert b"data: settings changed\r\n" in page.read()
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


async def _serve_page(app, send):
    """uvicorn 以外のサーバー(ASGI 2.4)の代わりに、画面 1 つの要求を app に渡す。"""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "2",
        "method": "GET",
        "scheme": "http",
        "path": "/api/views/v1/stream",
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1")],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 80),
    }
    await app(scope, asyncio.Event().wait, send)


def test_a_program_may_serve_the_app_itself_after_its_server_stopped():
    """止まった Server を、その後に同じタスクで受けた要求の Server と取り違えない。"""
    app = _view_app(refresh_interval_ms=60_000)
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    sent = []

    async def send(message):
        sent.append(message.get("body"))

    async def run():
        stop = functools.partial(setattr, server, "should_exit", True)
        asyncio.get_running_loop().call_later(0.2, stop)
        await server.serve()
        await asyncio.wait_for(_serve_page(app, send), 1)

    with pytest.raises(TimeoutError):  # 画面は開いたまま
        asyncio.run(run())
    assert [body[:14] for body in sent if body] == [b"event: message"]


def test_a_ping_is_not_sent_in_the_middle_of_an_event(monkeypatch):
    """gunicorn は HTTP/2 で、大きなイベントを分けて送る。"""
    app = _view_app("SELECT random() AS id, 2 AS v", refresh_interval_ms=250)
    monkeypatch.setattr(views_router, "_PING_INTERVAL", 0.01)
    sent = []

    async def send(message):
        sent.append("begin")
        await asyncio.sleep(0.05)
        sent.append("end")

    with pytest.raises(TimeoutError):  # 画面は開いたまま
        asyncio.run(asyncio.wait_for(_serve_page(app, send), 1))
    assert len(sent) > 10
    assert sent == ["begin", "end"] * (len(sent) // 2) + ["begin"] * (len(sent) % 2)


@pytest.mark.parametrize("sent_before", [0, 1], ids=["at-once", "after-the-start"])
def test_a_closed_page_ends_its_stream_without_an_error(sent_before):
    """ASGI 2.4 のサーバーでは、閉じた画面への ``send`` が OSError になる。"""
    app = _view_app()
    sent = []

    async def send(message):
        if len(sent) == sent_before:
            raise OSError
        sent.append(message["type"])

    asyncio.run(asyncio.wait_for(_serve_page(app, send), 10))
    assert sent == ["http.response.start"][:sent_before]


def test_a_waiting_page_is_pinged_even_while_the_query_runs(monkeypatch, loop):
    """途中の機器は、しばらく何も流れない接続を切る。"""
    app = _view_app()
    release = threading.Event()

    class SlowService:
        def get_snapshot(self, name):
            release.wait(10)
            return app.state.view_service.get_snapshot(name)

    monkeypatch.setattr(views_router, "_PING_INTERVAL", 0.1)
    app.dependency_overrides[get_view_service] = SlowService
    with _embedded_server(app, loop) as (_server, port):
        page = _open_stream(port)
        assert page.readline() == b": ping\r\n"
        release.set()
        _read_messages(page, 1)


def test_batch_skips_empty_names():
    with TestClient(_view_app()) as client:
        res = client.get("/api/views/batch?names=v1,,v1")
        assert res.status_code == 200
        views = res.json()["views"]
        assert "v1" in views  # 空セグメントは無視され、v1 は返る
