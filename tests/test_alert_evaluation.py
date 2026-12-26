"""アラート評価の入力と回数のテスト(PERF-09 / ARCH-01)。

評価するのはビューの全データ(limit なし)だけで、同じデータ(同じハッシュ)なら
評価し直さない。AlertScheduler と GET・一括取得・SSE が評価済みの記録を共有する。
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from monitor_app import AlertDisplay, AlertRule, MonitorConfig, TableDef, ViewDef
from monitor_app.api.routers.views import _sse_event_stream
from monitor_app.main import create_app
from monitor_app.services import alert_scheduler
from monitor_app.services.alert_scheduler import AlertScheduler
from monitor_app.services.alert_service import AlertEngine
from monitor_app.services.notifiers.base import ConsoleNotifier
from monitor_app.settings.runtime import AppSettings


def _config() -> MonitorConfig:
    return MonitorConfig(
        tables={"t": TableDef(columns={"id": "int", "temp": "float"})},
        views={"v": ViewDef(query="SELECT id, temp FROM t ORDER BY id")},
        alerts=[
            AlertRule(
                view="v",
                column="temp",
                op=">",
                value=80,
                level="critical",
                notify=["console"],
            )
        ],
    )


def _settings(**overrides) -> AppSettings:
    return AppSettings(_env_file=None, database_url="sqlite://", **overrides)


@pytest.fixture
def notified(monkeypatch) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        ConsoleNotifier,
        "send",
        lambda self, subject, body, level: sent.append((subject, level)),
    )
    return sent


def _eventually(check, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


@pytest.fixture
def evaluations(monkeypatch) -> list[str]:
    """ルール評価(_evaluate_locked)が実際に走った回数を数える。"""
    calls: list[str] = []
    original = AlertEngine._evaluate_locked

    def spy(self, view_name, rows):
        calls.append(view_name)
        return original(self, view_name, rows)

    monkeypatch.setattr(AlertEngine, "_evaluate_locked", spy)
    return calls


@pytest.fixture
def app():
    application = create_app(_config(), _settings())
    client = TestClient(application)
    client.post("/api/ingest/t", json=[{"id": 1, "temp": 20}, {"id": 2, "temp": 95}])
    return application


# ---------------------------------------------------------------------------
# AlertEngine.evaluate_view_if_changed
# ---------------------------------------------------------------------------
def test_same_digest_is_not_evaluated_again(evaluations):
    engine = AlertEngine(_config(), _settings())
    rows = [{"temp": 95}]
    assert engine.evaluate_view_if_changed("v", "d1", rows) is True
    assert engine.evaluate_view_if_changed("v", "d1", rows) is False
    assert evaluations == ["v"]
    assert engine.evaluate_view_if_changed("v", "d2", [{"temp": 20}]) is True
    assert engine.active_alerts() == []


def test_direct_evaluation_resets_the_memo():
    engine = AlertEngine(_config(), _settings())
    engine.evaluate_view_if_changed("v", "d1", [{"temp": 95}])
    engine.note_unreadable("v")
    engine.evaluate_view("v", [{"temp": 20}])  # 直接渡したデータで復帰した
    assert engine.active_alerts() == []
    # 同じハッシュでも、直接の評価で状態が変わったので評価し直す
    assert engine.evaluate_view_if_changed("v", "d1", [{"temp": 95}]) is True
    assert engine.active_alerts()


def test_older_snapshot_does_not_overwrite_a_newer_evaluation(notified):
    engine = AlertEngine(_config(), _settings())
    assert engine.evaluate_view_if_changed("v", "new", [{"temp": 20}], version=7)
    # 遅れて届いた古いデータ(違反あり)では評価し直さない(誤った発火を防ぐ)
    assert not engine.evaluate_view_if_changed("v", "old", [{"temp": 95}], version=3)
    assert engine.active_alerts() == []
    assert notified == []
    assert engine.evaluate_view_if_changed("v", "newer", [{"temp": 95}], version=8)
    assert [level for _, level in notified] == ["critical"]


# ---------------------------------------------------------------------------
# 止めてあるルール(enabled=False)
# ---------------------------------------------------------------------------
def _with_rules(*changes: dict) -> MonitorConfig:
    """_config() のルールの一部を変えたものを並べた設定。"""
    config = _config()
    [rule] = config.alerts
    config.alerts = [rule.model_copy(update=change) for change in changes]
    return config


def _levels(engine: AlertEngine) -> list[str]:
    return [alert["level"] for alert in engine.active_alerts()]


def test_a_disabled_rule_is_neither_evaluated_nor_notified(notified):
    engine = AlertEngine(_with_rules({"enabled": False}), _settings())
    engine.evaluate_view("v", [{"temp": 95}])
    assert engine.active_alerts() == []
    assert notified == []


def test_switching_a_rule_off_clears_its_alert_without_a_recovery_notice(notified):
    engine = AlertEngine(_config(), _settings())
    engine.evaluate_view("v", [{"temp": 95}])
    engine.reconfigure(_with_rules({"enabled": False}))
    assert engine.active_alerts() == []
    engine.evaluate_view("v", [{"temp": 20}])
    assert [subject for subject, _ in notified] == ["異常検知: v"]

    engine.reconfigure(_config())  # 動かし直すと、違反していれば新しく知らせる
    engine.evaluate_view("v", [{"temp": 95}])
    assert [subject for subject, _ in notified] == ["異常検知: v"] * 2


def test_a_lower_level_and_a_new_message_show_at_once_without_a_notice(notified):
    engine = AlertEngine(_with_rules({"notify": ["webhook"]}), _settings())
    engine.evaluate_view("v", [{"temp": 95}, {"temp": 96}])
    milder = {"level": "info", "message": "温度が高めです", "notify": ["console"]}
    engine.reconfigure(_with_rules(milder))
    [alert] = engine.active_alerts()
    assert (alert["level"], alert["message"]) == ("info", "温度が高めです")
    assert alert["count"] == 2
    engine.evaluate_view("v", [{"temp": 95}])
    assert len(notified) == 1  # 発火中のままなので、知らせ直さない


@pytest.mark.parametrize("order", [[True, False], [False, True]])
def test_a_disabled_rule_with_the_same_condition_changes_nothing(notified, order):
    engine = AlertEngine(_config(), _settings())
    engine.evaluate_view("v", [{"temp": 95}])
    engine.reconfigure(
        _with_rules(
            *({"enabled": on, "level": "critical" if on else "info"} for on in order)
        )
    )
    assert _levels(engine) == ["critical"]
    engine.evaluate_view("v", [{"temp": 96}])
    assert _levels(engine) == ["critical"]
    assert [subject for subject, _ in notified] == ["異常検知: v"]
    engine.evaluate_view("v", [{"temp": 20}])
    assert engine.active_alerts() == []
    assert [subject for subject, _ in notified] == ["異常検知: v", "復帰: v"]


@pytest.mark.parametrize("change", [{"level": "critical"}, {"notify": ["webhook"]}])
def test_a_more_severe_or_wider_alert_is_notified_again(notified, change):
    """重大さを上げるか、通知先を足したら、改めて知らせる。画面には、その間も出し続ける。"""
    before = {"level": "warning"}
    after = before | change
    engine = AlertEngine(_with_rules(before), _settings())
    engine.evaluate_view("v", [{"temp": 95}])
    for changed in (
        after,
        after | {"message": "温度が高い"},
    ):  # 評価の前に、2 回保存した
        engine.reconfigure(_with_rules(changed))
        assert _levels(engine) == [after["level"]]
    assert [level for _, level in notified] == ["warning"]
    for temp in (95, 96, 20):
        engine.evaluate_view("v", [{"temp": temp}])
    assert [level for _, level in notified] == ["warning", after["level"], "info"]


def test_an_alert_that_takes_over_the_limit_of_another_is_notified(notified):
    """2 つのルールの値を続けて変え、重大の新しい値が、発生中の注意の前の値と同じになった。"""
    engine = AlertEngine(
        _with_rules({"value": 99}, {"value": 90, "level": "warning"}), _settings()
    )
    engine.evaluate_view("v", [{"temp": 95}])
    engine.reconfigure(
        _with_rules({"value": 90}, {"value": 80, "level": "warning"}),
    )
    engine.evaluate_view("v", [{"temp": 95}])
    assert _levels(engine) == ["critical", "warning"]
    assert [level for _, level in notified] == ["warning", "critical", "warning"]


# ---------------------------------------------------------------------------
# 条件が同じルール
# ---------------------------------------------------------------------------
def test_rules_with_the_same_condition_all_show_and_notify(notified):
    engine = AlertEngine(
        _with_rules({"message": "A"}, {"level": "info", "message": "B"}), _settings()
    )
    engine.evaluate_view("v", [{"temp": 95}])
    alerts = [(a["level"], a["message"]) for a in engine.active_alerts()]
    assert alerts == [("critical", "A"), ("info", "B")]
    assert [level for _, level in notified] == ["critical", "info"]
    engine.evaluate_view("v", [{"temp": 20}])
    assert engine.active_alerts() == []
    assert [subject for subject, _ in notified][2:] == ["復帰: v"] * 2


def test_adding_a_rule_with_the_same_condition_keeps_the_first_one(notified):
    """発火中の重大なアラートは、同じ条件の軽いアラートを足しても、消しても残る。"""
    engine = AlertEngine(_config(), _settings())
    engine.evaluate_view("v", [{"temp": 95}])
    engine.reconfigure(_with_rules({}, {"level": "info"}))
    assert _levels(engine) == ["critical"]
    engine.evaluate_view("v", [{"temp": 95}])
    assert _levels(engine) == ["critical", "info"]
    assert [level for _, level in notified] == ["critical", "info"]

    engine.reconfigure(_config())
    assert _levels(engine) == ["critical"]
    engine.reconfigure(_with_rules({"level": "info"}))  # 1 つ目を消した
    assert _levels(engine) == ["info"]
    engine.evaluate_view("v", [{"temp": 95}])
    assert len(notified) == 2


def test_moving_or_deleting_other_rules_does_not_notify_again(notified):
    rules = [{"message": "A"}, {"value": 90, "message": "B"}]
    engine = AlertEngine(_with_rules(*rules), _settings())
    engine.evaluate_view("v", [{"temp": 95}])
    for kept in (rules[::-1], rules[1:]):
        engine.reconfigure(_with_rules(*kept))
        messages = {alert["message"] for alert in engine.active_alerts()}
        assert messages == {rule["message"] for rule in kept}
        engine.evaluate_view("v", [{"temp": 95}])
    assert len(notified) == 2


# ---------------------------------------------------------------------------
# message の無いルールの文(列の見出しと条件から作る)
# ---------------------------------------------------------------------------
def _headed(**change) -> MonitorConfig:
    """列に見出しを付けた _config()。"""
    config = _with_rules(change)
    config.views["v"].labels = {"temp": "温度(℃)"}
    return config


@pytest.mark.parametrize(
    ("op", "value", "text"),
    [
        (">", 80, "温度(℃)が 80 より大きい行があります"),
        (">=", 2.5, "温度(℃)が 2.5 以上の行があります"),
        ("<", -5, "温度(℃)が -5 より小さい行があります"),
        ("<=", 1234567, "温度(℃)が 1234567 以下の行があります"),
        ("==", 0, "温度(℃)が 0 と等しい行があります"),
        ("!=", 0, "温度(℃)が 0 と等しくない行があります"),
    ],
)
def test_a_rule_without_a_message_is_told_in_a_sentence(op, value, text):
    engine = AlertEngine(_headed(op=op, value=value), _settings())
    engine.evaluate_view("v", [{"temp": value + d} for d in (-1, 0, 1)])
    assert [alert["message"] for alert in engine.active_alerts()] == [text]


def test_the_sentence_uses_the_column_name_when_there_is_no_heading():
    engine = AlertEngine(_config(), _settings())
    engine.evaluate_view("v", [{"temp": 95}])
    [alert] = engine.active_alerts()
    assert alert["message"] == "tempが 80 より大きい行があります"


@pytest.mark.parametrize(
    ("message", "text"),
    [("", "温度(℃)が 80 より大きい行があります"), ("高温です", "高温です")],
)
def test_notifications_carry_the_text_that_the_screens_show(monkeypatch, message, text):
    bodies: list[str] = []
    monkeypatch.setattr(
        ConsoleNotifier, "send", lambda self, subject, body, level: bodies.append(body)
    )
    engine = AlertEngine(_headed(message=message), _settings())
    engine.evaluate_view("v", [{"temp": 95}, {"temp": 96}])
    engine.evaluate_view("v", [{"temp": 20}])
    assert bodies == [f"{text}(2 件)", f"「{text}」は解消しました"]


def test_a_new_heading_shows_before_the_next_evaluation():
    engine = AlertEngine(_config(), _settings())
    engine.evaluate_view("v", [{"temp": 95}])
    engine.reconfigure(_headed())
    [alert] = engine.active_alerts()
    assert alert["message"] == "温度(℃)が 80 より大きい行があります"


def test_alert_display_changes_neither_the_api_nor_the_notifications(notified):
    config = _with_rules({"level": "warning"})
    config.alert_display = AlertDisplay(warning="off")
    client = TestClient(create_app(config, _settings()))
    client.post("/api/ingest/t", json=[{"id": 1, "temp": 95}])
    alerts = client.get("/api/views/v").json()["alerts"]
    assert [a["level"] for a in alerts] == ["warning"]
    assert client.get("/api/alerts").json()["alerts"] == alerts
    assert [level for _, level in notified] == ["warning"]


# ---------------------------------------------------------------------------
# HTTP の読み取り経路
# ---------------------------------------------------------------------------
def test_paged_get_does_not_evaluate_but_reports_active_alerts(app, evaluations):
    client = TestClient(app)
    page = client.get("/api/views/v", params={"limit": 1}).json()
    assert evaluations == []  # 一部の行では評価しない
    assert page["alerts"] == []

    client.get("/api/views/v")  # 全データで評価 → 発火
    page = client.get("/api/views/v", params={"limit": 1}).json()
    assert len(page["alerts"]) == 1  # ページにも現在のアラートは付く
    assert evaluations == ["v"]


def test_repeated_reads_of_unchanged_data_evaluate_once(app, evaluations, notified):
    client = TestClient(app)
    for _ in range(5):
        client.get("/api/views/v")
        client.get("/api/views/batch", params={"names": "v"})
    assert evaluations == ["v"]
    assert [level for _, level in notified] == ["critical"]


def test_a_data_change_is_evaluated_again(app, evaluations, notified):
    client = TestClient(app)
    client.get("/api/views/v")
    client.put("/api/tables/t/2", json={"temp": 30})  # 違反が解消
    assert client.get("/api/views/v").json()["alerts"] == []
    assert evaluations == ["v", "v"]
    assert [level for _, level in notified] == ["critical", "info"]


def test_scheduler_and_requests_share_the_evaluation(app, evaluations):
    scheduler = AlertScheduler(app.state.alert_engine, app.state.view_service, 1.0)
    scheduler.run_once()
    TestClient(app).get("/api/views/v")
    scheduler.run_once()
    assert evaluations == ["v"]
    assert app.state.alert_engine.active_alerts()


def test_sse_evaluates_full_data(app, evaluations):
    flags = [False, True]

    async def is_disconnected():
        return flags.pop(0)

    async def drive():
        return [
            ev
            async for ev in _sse_event_stream(
                app.state.view_service,
                app.state.alert_engine,
                "v",
                0.0,
                is_disconnected,
            )
        ]

    events = asyncio.run(drive())
    assert evaluations == ["v"]
    assert '"critical"' in events[0]["data"]


def test_sse_sends_a_new_frame_when_only_the_alerts_change():
    config = _config()
    config.views["w"] = ViewDef(query="SELECT 1 AS id, 1.0 AS temp")
    config.alerts.append(AlertRule(view="w", column="temp", op=">", value=80))
    app = create_app(config, _settings())
    engine = app.state.alert_engine
    calls = {"n": 0}
    flags = [False, False, False, True]

    async def is_disconnected():
        calls["n"] += 1
        if calls["n"] == 2:
            # v のデータはそのままで、別のビュー w のアラートが発火した
            engine.evaluate_view("w", [{"temp": 99}])
        return flags.pop(0)

    async def drive():
        return [
            ev
            async for ev in _sse_event_stream(
                app.state.view_service, engine, "v", 0.0, is_disconnected
            )
        ]

    events = asyncio.run(drive())
    assert len(events) == 2  # データが同じでもアラートが変われば送り直す
    assert '"alerts":[]' in events[0]["data"]
    assert '"view":"w"' in events[1]["data"]


def test_paginating_client_with_the_scheduler_does_not_flap(notified):
    """監査の再現手順: ページ取得するクライアントとスケジューラが交互に動いても通知は 1 回。"""
    app = create_app(_config(), _settings())
    client = TestClient(app)
    client.post("/api/ingest/t", json=[{"id": 1, "temp": 20}, {"id": 2, "temp": 95}])
    scheduler = AlertScheduler(app.state.alert_engine, app.state.view_service, 1.0)
    for _ in range(5):
        scheduler.run_once()
        client.get("/api/views/v", params={"limit": 1})
        client.get("/api/views/v", params={"limit": 1, "offset": 0})
    deadline = time.monotonic() + 1.0
    while not notified and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [level for _, level in notified] == ["critical"]


def test_rules_that_cannot_be_checked_are_reported_as_a_warning(tmp_path, notified):
    """確かめられないルールがあるのに「アラートはありません」と出さない。"""
    config = _config()
    [rule] = config.alerts
    config.views["late"] = ViewDef(query="SELECT temp FROM late", title="後の表")
    config.alerts = [
        rule.model_copy(update={"view": "late", **changes})
        for changes in ({}, {"op": "<", "value": 0}, {"value": 5, "enabled": False})
    ]
    path = tmp_path / "app.db"
    settings = AppSettings(_env_file=None, database_url=f"sqlite:///{path}")
    app = create_app(config, settings)
    scheduler = AlertScheduler(app.state.alert_engine, app.state.view_service, 1.0)

    def alerts(sql: str = "") -> list[tuple]:
        with sqlite3.connect(path) as db:
            db.executescript(sql)
        scheduler.run_once()
        body = TestClient(app).get("/api/alerts").json()
        return [(a["level"], a["view_title"], a["count"]) for a in body["alerts"]]

    fired, unchecked = ("critical", "後の表", 1), ("warning", "後の表", 2)
    assert alerts() == [unchecked]
    assert notified == []
    assert alerts("CREATE TABLE late (temp); INSERT INTO late VALUES (95)") == [fired]
    # 発火中のアラートは、最後に確かめた状態のまま残す
    assert alerts("ALTER TABLE late RENAME TO gone") == [fired, unchecked]
    assert alerts("ALTER TABLE gone RENAME TO late; UPDATE late SET temp = 20") == []
    assert [level for _, level in notified] == ["critical", "info"]


def test_a_rule_whose_column_is_gone_is_reported_and_keeps_its_alert(
    tmp_path, notified
):
    """列の名前を変えただけで、出ていたアラートが「解消」したことにしない。"""
    config = _config()
    [rule] = config.alerts
    config.views["v"] = ViewDef(query="SELECT * FROM t", labels={"temp": "温度"})
    config.alerts.append(rule.model_copy(update={"op": "<", "value": 0}))
    path = tmp_path / "app.db"
    app = create_app(
        config, AppSettings(_env_file=None, database_url=f"sqlite:///{path}")
    )
    scheduler = AlertScheduler(app.state.alert_engine, app.state.view_service, 1.0)

    def alerts(sql: str) -> list[tuple]:
        with sqlite3.connect(path) as db:
            db.executescript(sql)
        scheduler.run_once()
        body = TestClient(app).get("/api/alerts").json()
        return [(a["level"], a["message"], a["count"]) for a in body["alerts"]]

    fired = ("critical", "温度が 80 より大きい行があります", 1)
    unchecked = (
        "warning",
        "「温度」という列がないため、確認できないアラートがあります",
        2,
    )
    assert alerts("INSERT INTO t VALUES (1, 95)") == [fired]
    assert alerts("ALTER TABLE t RENAME COLUMN temp TO temperature") == [
        fired,
        unchecked,
    ]
    assert alerts("ALTER TABLE t RENAME COLUMN temperature TO temp") == [fired]
    assert [level for _, level in notified] == ["critical"]

    # 行が 1 つも無くなれば、当てはまる行も無い
    alerts("ALTER TABLE t RENAME COLUMN temp TO temperature")
    assert alerts("DELETE FROM t") == []
    assert [level for _, level in notified] == ["critical", "info"]
    assert alerts("INSERT INTO t VALUES (2, 95)") == [unchecked]

    # SQL とルールの列を一緒に変えたとき、変える前のデータを見て「列がない」と言わない
    config = config.model_copy(deep=True)
    config.views["v"] = ViewDef(query="SELECT temperature AS celsius FROM t")
    for rule in config.alerts:
        rule.column = "celsius"
    app.state.services.apply_config(config)
    assert TestClient(app).get("/api/alerts").json()["alerts"] == []


@pytest.fixture
def locked(tmp_path, monkeypatch):
    """SQL の終わらないビュー ``locked`` にも、``v`` と同じルールがあるアプリ。

    ``locks`` は、その SQL の 1 回目と、2 回目からが待つ鍵。1 回目は、開くと失敗する。
    """
    monkeypatch.setattr(alert_scheduler, "PATIENCE", 0.3)
    # 1 度待てば必ず過ぎる長さ(Windows の時計は、約 16 ミリ秒ごとにしか進まない)
    monkeypatch.setattr(alert_scheduler, "LIMIT", 0.2)
    config = _config()
    [rule] = config.alerts
    config.views["locked"] = ViewDef(query="SELECT wait_for_lock() AS temp")
    config.alerts.insert(0, rule.model_copy(update={"view": "locked"}))
    settings = AppSettings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'app.db'}",
        view_cache_ttl_ms=0,
    )
    app = create_app(config, settings)
    locks = [threading.Event(), threading.Event()]
    waiting: list[threading.Thread] = []

    def wait_for_lock() -> int:
        lock = locks[1 if waiting else 0]
        waiting.append(threading.current_thread())
        lock.wait(10)
        if lock is locks[0]:
            raise RuntimeError("DB との通信が切れた")
        return 95

    engine = app.state.view_service.db.engine
    event.listen(
        engine,
        "connect",
        lambda conn, _: conn.create_function("wait_for_lock", 0, wait_for_lock),
    )
    engine.dispose()
    client = TestClient(app)
    client.post("/api/ingest/t", json=[{"id": 1, "temp": 95}])

    def alerts() -> list[tuple]:
        body = client.get("/api/alerts").json()
        return [(a["level"], a["view"]) for a in body["alerts"]]

    [scheduler] = app.state.services.background_tasks
    yield SimpleNamespace(
        services=app.state.services,
        check=scheduler.run_once,
        alerts=alerts,
        locks=locks,
        waiting=waiting,
    )
    for lock in locks:
        lock.set()


def test_a_view_that_never_answers_does_not_stop_the_other_checks(locked, monkeypatch):
    """表のロックなどで SQL が終わらないビューがあっても、ほかのアラートを見逃さない。"""
    with monkeypatch.context() as patch:
        patch.setattr(alert_scheduler, "LIMIT", 60)
        for _ in range(3):
            locked.check()
        assert _eventually(lambda: locked.alerts() == [("critical", "v")])
        assert len(locked.waiting) == 1  # 待っている間は、もう 1 本実行しない
    locked.check()
    assert locked.alerts() == [("critical", "v"), ("warning", "locked")]


def test_a_check_that_was_given_up_is_reported_only_once(locked, caplog):
    """通信の切断で終わらない確認が残っていても、次の確認ができれば、知らせは消えたまま。"""
    locked.locks[1].set()
    locked.check()
    assert _eventually(
        lambda: locked.check() or ("critical", "locked") in locked.alerts()
    )
    both = [("critical", "v"), ("critical", "locked")]
    for _ in range(3):
        time.sleep(0.3)
        locked.check()
        assert locked.alerts() == both
    # 残っていた確認が失敗しても、後の確認の結果のまま
    locked.locks[0].set()
    locked.waiting[0].join()
    assert locked.alerts() == both
    failures = [r for r in caplog.records if "評価に失敗" in r.getMessage()]
    assert len(failures) == 1


def test_a_corrected_sql_is_checked_without_waiting_for_the_old_one(
    locked, monkeypatch
):
    """終わらない SQL を画面で直したら、前の SQL が終わっていなくても確かめる。"""
    monkeypatch.setattr(alert_scheduler, "LIMIT", 60)
    locked.check()
    config = locked.services.config.model_copy(deep=True)
    config.views["locked"] = ViewDef(query="SELECT 95 AS temp")
    locked.services.apply_config(config)
    locked.check()
    assert _eventually(lambda: ("critical", "locked") in locked.alerts())


def test_alerts_are_checked_as_soon_as_the_server_starts():
    """最初の確認を待つ間、「アラートはありません」と出さない。"""
    config = _config()
    config.refresh_interval_ms = 3_600_000
    app = create_app(config, _settings())
    TestClient(app).post("/api/ingest/t", json=[{"id": 1, "temp": 95}])
    with TestClient(app) as client:
        assert _eventually(lambda: client.get("/api/alerts").json()["alerts"])


def test_scheduler_falls_back_for_duck_typed_engines():
    class _Engine:
        def __init__(self):
            self.evaluated = []

        def alert_views(self):
            return ["v"]

        def evaluate_view(self, name, rows):
            self.evaluated.append((name, rows))

    class _Snapshots:  # get_snapshot はあるがエンジンが旧来のもの
        def get_snapshot(self, name):
            raise AssertionError("使わない")

        def get_view(self, name):
            return {"data": [{"temp": 1}]}

    engine = _Engine()
    AlertScheduler(engine, _Snapshots(), 1.0).run_once()
    assert engine.evaluated == [("v", [{"temp": 1}])]
