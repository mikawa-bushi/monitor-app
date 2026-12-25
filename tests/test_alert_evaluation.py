"""アラート評価の入力と回数のテスト(PERF-09 / ARCH-01)。

評価するのはビューの全データ(limit なし)だけで、同じデータ(同じハッシュ)なら
評価し直さない。AlertScheduler と GET・一括取得・SSE が評価済みの記録を共有する。
"""

from __future__ import annotations

import asyncio
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from monitor_app import AlertDisplay, AlertRule, MonitorConfig, TableDef, ViewDef
from monitor_app.api.routers.views import _sse_event_stream
from monitor_app.main import create_app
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


def test_a_new_level_and_message_show_before_the_next_evaluation(notified):
    engine = AlertEngine(_config(), _settings())
    engine.evaluate_view("v", [{"temp": 95}, {"temp": 96}])
    engine.reconfigure(_with_rules({"level": "info", "message": "温度が高めです"}))
    [alert] = engine.active_alerts()
    assert (alert["level"], alert["message"]) == ("info", "温度が高めです")
    assert alert["count"] == 2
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


# ---------------------------------------------------------------------------
# HTTP の読み取り経路
# ---------------------------------------------------------------------------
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
