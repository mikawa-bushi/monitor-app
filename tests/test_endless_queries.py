"""SQL がいつまでも終わらないビューがあっても、残りの画面・設定・アラートが使える。

表のロックや通信の切断の代わりに、鍵が開くまで待つ SQL の関数 ``wait_for_lock()`` を使う。
"""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from types import SimpleNamespace

import anyio
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from monitor_app import AlertRule, KpiCard, MonitorConfig, TableDef, ViewDef
from monitor_app.api.routers import views as views_router
from monitor_app.db import running
from monitor_app.main import create_app
from monitor_app.services import alert_scheduler, view_service
from monitor_app.settings.runtime import AppSettings


def _eventually(condition, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    """SQL の終わらないビュー ``locked0`` … と、ふつうのビュー ``free`` のあるアプリを作る。

    ``waits`` は、終わるのを待っている SQL の数。``unlock`` を立てると、どれも終わる。
    ``queries`` で、``functions`` の関数を使う SQL のビューを足せる。
    """
    monkeypatch.setattr(running, "PATIENCE", 0.5)
    for module in (alert_scheduler, view_service):
        monkeypatch.setattr(module, "PATIENCE", 0.2)
        monkeypatch.setattr(module, "IMPATIENCE", 0.02)
    monkeypatch.setattr(alert_scheduler, "LIMIT", 0.5)
    unlock = threading.Event()

    def make(locked: int, queries=None, functions=(), **settings) -> SimpleNamespace:
        views = {
            f"locked{i}": ViewDef(query=f"SELECT wait_for_lock() AS temp, {i} AS n")
            for i in range(locked)
        }
        views["free"] = ViewDef(query="SELECT id, temp FROM t")
        more = {name: ViewDef(query=sql) for name, sql in (queries or {}).items()}
        config = MonitorConfig(
            tables={"t": TableDef(columns={"id": "int", "temp": "float"})},
            views=views | more,
            alerts=[AlertRule(view=v, column="temp", op=">", value=80) for v in views],
            kpis={"n": KpiCard(title="件数", query="SELECT COUNT(*) FROM t")},
        )
        url = f"sqlite:///{(tmp_path / 'app.db').as_posix()}"
        app = create_app(
            config, AppSettings(_env_file=None, database_url=url, **settings)
        )
        waits: list[None] = []
        reachable = threading.Event()

        def wait_for_lock() -> int:
            if reachable.is_set():
                return 95
            waits.append(None)
            unlock.wait(30)
            waits.pop()
            return 95

        def add_functions(conn, _) -> None:
            for function in (wait_for_lock, *functions):
                count = function.__code__.co_argcount
                conn.create_function(function.__name__, count, function)

        engine = app.state.db.engine
        event.listen(engine, "connect", add_functions)
        engine.dispose()
        [scheduler] = app.state.services.background_tasks
        client = TestClient(app, raise_server_exceptions=False)
        client.post("/api/ingest/t", json=[{"id": 1, "temp": 95}])
        return SimpleNamespace(
            app=app,
            client=client,
            check=scheduler.run_once,
            waits=waits,
            unlock=unlock,
            reconnect=reachable.set,
        )

    yield make
    unlock.set()


@pytest.fixture
def clock(monkeypatch):
    """順番待ちの時計。``clock.ahead`` 秒だけ進んでいる。"""
    clock = SimpleNamespace(ahead=0.0)
    clock.monotonic = lambda: time.monotonic() + clock.ahead
    monkeypatch.setattr(running, "time", clock)
    monkeypatch.setattr(running, "PATIENCE", 30)
    return clock


def _open(client: TestClient, *paths: str) -> None:
    """応答を待たずに開く(終わらない SQL の画面は、応答も返らない)。"""
    for path in paths:
        threading.Thread(target=client.get, args=(path,), daemon=True).start()


def _repeat_until_full(s: SimpleNamespace, path: str) -> None:
    """終わらない SQL を、同時に実行してよい数まで実行させる。"""
    for already in range(1 + running.REPEATS):
        _open(s.client, path)
        assert _eventually(lambda n=already: len(s.waits) > n)


def _alerting_views(client: TestClient) -> list[str]:
    body = client.get("/api/alerts").json()
    return [a["view"] for a in body["alerts"] if "確認できない" not in a["message"]]


@pytest.mark.parametrize("ttl_ms", [1000, 0])
def test_endless_queries_leave_connections_for_everything_else(make_app, ttl_ms):
    """画面・アラート・設定の保存が何度やり直しても、DB への接続を使い切らない。"""
    s = make_app(8, view_cache_ttl_ms=ttl_ms)
    for i in range(6):
        s.check()
        _open(s.client, "/api/views/locked0", "/api/views/batch?names=locked1,locked2")
        row = {"id": 2 + i, "temp": 20}
        assert s.client.post("/api/ingest/t", json=row).status_code == 200
        revision = s.client.get("/api/settings").json()["revision"]
        body = {"settings": {"app_title": f"題 {i}"}, "revision": revision}
        assert s.client.patch("/api/settings", json=body).status_code == 200
        time.sleep(0.2)
    assert s.client.get("/api/health").status_code == 200
    assert s.client.get("/api/kpis").json()["kpis"][0]["value"] == 7
    assert len(s.client.get("/api/views/free").json()["data"]) == 7
    assert _alerting_views(s.client) == ["free"]
    assert len(s.waits) >= 8

    # 鍵が開けば、何もしなくても元に戻る
    s.unlock.set()
    assert _eventually(lambda: s.check() or len(_alerting_views(s.client)) == 9)
    assert _eventually(lambda: s.app.state.db.engine.pool.checkedout() == 0)


def test_pages_that_cannot_wait_do_not_pile_up_queries(make_app, monkeypatch):
    """誰も書き込まない間も、待ちきれない画面が、終わらない SQL を増やし続けない。"""
    monkeypatch.setattr(running, "PATIENCE", 20)
    s = make_app(1)
    s.app.state.view_service.cache.wait_timeout = 0.05
    _open(s.client, *["/api/views/locked0"] * 12)
    assert _eventually(lambda: len(s.waits) == 1 + running.REPEATS)
    time.sleep(0.5)
    assert len(s.waits) == 1 + running.REPEATS


def test_a_table_page_is_told_when_its_query_does_not_end(make_app, monkeypatch):
    """表の画面は「自動更新中」のまま止まらない。SQL が終われば、データが届く。"""
    monkeypatch.setattr(views_router, "_FRAME_WAIT", 0.3)
    s = make_app(1)
    events: list[str] = []
    deadline = time.monotonic() + 20

    async def is_disconnected() -> bool:
        return len(events) == 2 or time.monotonic() > deadline

    async def drive() -> None:
        services = s.app.state.services
        async for sent in views_router._sse_event_stream(
            services.view_service, services.alert_engine, "locked0", 0, is_disconnected
        ):
            events.append(sent["event"])
            s.unlock.set()

    asyncio.run(drive())
    assert events == ["failed", "message"]


def test_a_table_page_tries_a_lost_query_again(make_app):
    """通信が切れて終わらない SQL の結果を、表の画面はいつまでも待たず、自分で読む。"""
    s = make_app(1)
    s.app.state.view_service.cache.wait_timeout = 0.1
    _open(s.client, "/api/views/locked0")
    assert _eventually(lambda: s.waits)
    s.reconnect()

    async def read() -> tuple:
        services = s.app.state.services
        with anyio.fail_after(10):
            return await views_router._next_frame(
                services.view_service, services.alert_engine, "locked0", None
            )

    _, data = asyncio.run(read())
    assert '"temp":95' in data


def test_the_app_stays_usable_when_every_view_is_endless(make_app):
    """ビューがいくつ止まっても、設定の保存・書き込み・状態の確認がすぐにできる。"""
    s = make_app(20)
    s.app.state.view_service.cache.wait_timeout = 0.1
    everything = running.MOST + running.RETRIES
    assert _eventually(lambda: s.check() or len(s.waits) == everything)
    started = time.monotonic()
    db = s.app.state.db
    with db.connect(), db.connect(), db.connect():  # 書き込みが 3 つ重なっても
        pass
    assert s.client.get("/api/health").status_code == 200
    assert s.client.post("/api/ingest/t", json={"id": 2, "temp": 1}).status_code == 200
    revision = s.client.get("/api/settings").json()["revision"]
    body = {"settings": {"app_title": "題"}, "revision": revision}
    assert s.client.patch("/api/settings", json=body).status_code == 200
    assert time.monotonic() - started < 15  # 接続が無ければ、30 秒待つ


def test_the_other_views_are_checked_soon_when_many_are_endless(make_app, monkeypatch):
    """同じ表を読むビューがまとめて止まっても、ほかのビューのアラートが遅れない。"""
    monkeypatch.setattr(alert_scheduler, "PATIENCE", 1.0)
    s = make_app(8)
    started = time.monotonic()
    s.check()
    assert _alerting_views(s.client) == ["free"]
    assert time.monotonic() - started < 4  # 1 つずつ待つと 8 秒かかる


def _batch(s: SimpleNamespace, locked: int) -> tuple[list[str], list[str], float]:
    """トップページのまとめての取得。(返ったビュー, 取得できなかったビュー, 秒数)。"""
    names = ",".join([*(f"locked{i}" for i in range(locked)), "free"])
    started = time.monotonic()
    body = s.client.get(f"/api/views/batch?names={names}").json()
    return list(body["views"]), body["failed"], time.monotonic() - started


def test_the_dashboard_waits_only_once_for_all_endless_views(make_app, monkeypatch):
    """終わらないビューがいくつあっても、画面があきらめる前に、残りのグラフと表を返す。"""
    monkeypatch.setattr(views_router, "_BATCH_WAIT", 1.0)
    monkeypatch.setattr(view_service, "PATIENCE", 1.0)  # 1 つずつ待つと 5 秒かかる
    s = make_app(5)
    locked = [f"locked{i}" for i in range(5)]
    views, failed, seconds = _batch(s, 5)
    assert (views, failed) == (["free"], locked)
    assert 0.9 < seconds < 3
    views, failed, seconds = _batch(s, 5)  # 止まったと分かったビューは、もう待たない
    assert (views, failed) == (["free"], locked)
    assert seconds < 0.9
    s.unlock.set()
    assert _eventually(lambda: _batch(s, 5)[1] == [])


def test_the_dashboard_waits_for_a_slow_view(make_app, monkeypatch):
    """遅いだけのビューは、終わるまで待って、ほかと一緒に返す。"""
    monkeypatch.setattr(views_router, "_BATCH_WAIT", 20)
    s = make_app(2)
    threading.Timer(0.6, s.unlock.set).start()
    views, failed, _ = _batch(s, 2)
    assert (views, failed) == (["locked0", "locked1", "free"], [])


def test_the_dashboard_tries_an_endless_view_again(make_app, monkeypatch):
    """通信が切れて終わらない SQL は、やり直せば読める。画面を開き直さなくても、元に戻る。"""
    monkeypatch.setattr(views_router, "_BATCH_WAIT", 0.5)
    s = make_app(1)
    s.app.state.view_service.cache.wait_timeout = 0.5
    assert _batch(s, 1)[1] == ["locked0"]
    s.reconnect()
    assert _eventually(lambda: _batch(s, 1)[1] == [])


def test_a_slow_view_comes_back_to_the_dashboard_while_rows_arrive(make_app):
    """1 回失敗しただけの遅いビューは、読む間に次の行が入り続けても、元に戻る。"""
    broken = threading.Event()
    started: list[threading.Event] = []

    def report() -> int:
        if broken.is_set():
            raise RuntimeError("1 回だけの失敗")
        started.append(threading.Event())
        if len(started) > 1:
            started[-2].set()  # 前の実行は、次の要求が待つ間に終わる
        started[-1].wait(0.3)
        return 1

    s = make_app(0, {"report": "SELECT report() AS x"}, [report])
    ids = itertools.count(2)

    def poll() -> list[str]:
        s.client.post("/api/ingest/t", json=[{"id": next(ids), "temp": 20}])
        return s.client.get("/api/views/batch?names=report").json()["failed"]

    assert poll() == []
    broken.set()
    assert poll() == ["report"]
    broken.clear()
    assert [poll() for _ in range(5)][-1] == []


@pytest.mark.parametrize("lost", ["a", "aabb", "aaab"])
def test_a_view_is_read_again_though_its_lost_queries_never_end(make_app, clock, lost):
    """通信が切れた SQL が、重なりの枠をふさいだまま終わらなくても、やり直して読める。"""
    end = threading.Event()
    started: list[str] = []

    def read(name: str) -> int:
        started.append(name)
        if len(started) <= len(lost):
            end.wait(30)
        return 1

    queries = {name: f"SELECT read('{name}') AS x" for name in "ab"}
    s = make_app(0, queries, [read], view_cache_ttl_ms=0)
    for already, name in enumerate(lost):
        _open(s.client, f"/api/views/{name}")
        assert _eventually(lambda n=already: len(started) > n)
    clock.ahead = 40
    asked = time.monotonic()
    assert [s.client.get("/api/views/a").status_code for _ in range(3)] == [200] * 3
    assert time.monotonic() - asked < 5
    end.set()


def test_the_batch_names_an_endless_view_and_returns_the_others(make_app, clock):
    """トップページは、終わらないビューがあっても、残りのグラフと表をすぐに出せる。"""
    s = make_app(1, view_cache_ttl_ms=0)
    for already, clock.ahead in enumerate([0, 31, 63]):
        _open(s.client, "/api/views/locked0")
        assert _eventually(lambda n=already: len(s.waits) > n)
    clock.ahead = 100  # 次のやり直しまで、まだ間がある
    started = time.monotonic()
    body = s.client.get("/api/views/batch?names=locked0,free").json()
    assert (list(body["views"]), body["failed"]) == (["free"], ["locked0"])
    assert time.monotonic() - started < 0.8


@pytest.mark.parametrize("path", ["/api/views/free", "/api/kpis"])
def test_a_corrected_sql_does_not_wait_for_the_endless_one(make_app, monkeypatch, path):
    """終わらない SQL を画面で直したら、前の SQL が終わっていなくても、すぐに値が出る。"""
    monkeypatch.setattr(running, "PATIENCE", 20)
    s = make_app(0, view_cache_ttl_ms=0)

    def change_sql(sql: str) -> None:
        config = s.app.state.services.config.model_copy(deep=True)
        config.views["free"].query = config.kpis["n"].query = sql
        s.app.state.services.apply_config(config)

    change_sql("SELECT wait_for_lock() AS x")
    _repeat_until_full(s, path)
    _open(s.client, path, path)  # 順番を待つ 1 つに、もう 1 つが相乗りする
    assert _eventually(lambda: s.app.state.view_service.cache.stats["waits"])
    change_sql("SELECT 7 AS x")
    started = time.monotonic()
    assert "7" in s.client.get(path).text
    assert time.monotonic() - started < 5


def test_many_requests_for_slow_views_wait_for_their_turn(make_app, monkeypatch):
    """終わらないのでなく遅いだけの SQL は、順番を待って、どの画面にも答える。"""
    monkeypatch.setattr(running, "PATIENCE", 30)
    now: list[str] = []
    at_once: list[int] = []

    def slow(name: str) -> str:
        now.append(name)
        at_once.append(len(now))
        time.sleep(0.05)
        now.remove(name)
        return name

    queries = {f"slow{i}": f"SELECT slow('{i}') AS x" for i in range(16)}
    s = make_app(0, queries, [slow], view_cache_ttl_ms=0)
    answers: list[int] = []

    def get(path: str) -> None:
        answers.append(s.client.get(path).status_code)

    paths = ["/api/views/slow0"] * 12 + [f"/api/views/slow{i}" for i in range(16)]
    threads = [threading.Thread(target=get, args=(path,)) for path in paths]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert answers == [200] * len(paths)
    assert time.monotonic() - started < 15  # 前の SQL が終わると、すぐ次が始まる
    # 書き込みと設定の分は、いつも残る
    assert max(at_once) <= running.MOST + running.RETRIES
