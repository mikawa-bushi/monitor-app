"""アラートのルールの試し見(POST /api/settings/alert-preview)のテスト。

保存する前のルールが、今のデータの何行に当てはまり、画面にどう出るかを返す。判定も
アラートの形も実際の評価(AlertEngine)と同じ関数で作り、何も保存せず、通知もしない。
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from monitor_app import MonitorConfig, TableDef, ViewDef
from monitor_app.main import create_app
from monitor_app.services.notifiers.base import ConsoleNotifier
from monitor_app.settings.runtime import AppSettings

#: いろいろな型の値(SQLite の text() では返らない NaN と Decimal も入れる)。
VALUES = [0, 2, 14, None, "7", "x", Decimal("2.5"), float("nan"), float("inf"), True]


@pytest.fixture
def sent(monkeypatch) -> list[str]:
    """送った通知の件名。"""
    subjects: list[str] = []
    monkeypatch.setattr(
        ConsoleNotifier,
        "send",
        lambda self, subject, body, level: subjects.append(subject),
    )
    return subjects


@pytest.fixture
def client(sent) -> TestClient:
    config = MonitorConfig(
        tables={
            "lots": TableDef(columns={"id": "int", "name": "str", "days_left": "int"})
        },
        views={
            "expiring": ViewDef(
                query="SELECT name, days_left FROM lots ORDER BY id",
                title="期限が近いロット",
                labels={"name": "品名"},
            ),
            "none": ViewDef(query="SELECT days_left FROM lots WHERE id < 0"),
            "broken": ViewDef(query="SELECT days_left FROM gone"),
        },
    )
    client = TestClient(create_app(config, AppSettings(database_url="sqlite://")))
    rows = [("a", 0), ("b", 2), ("c", 14), ("d", None)]
    client.post(
        "/api/ingest/lots",
        json=[{"id": i, "name": n, "days_left": d} for i, (n, d) in enumerate(rows, 1)],
    )
    return client


def _rule(**values) -> dict:
    return {"view": "expiring", "column": "days_left", "op": "<", "value": 3, **values}


def _preview(client: TestClient, rule: dict, **headers):
    return client.post("/api/settings/alert-preview", json=rule, headers=headers)


def _save(client: TestClient, rule: dict) -> None:
    revision = client.get("/api/settings").json()["revision"]
    body = {"settings": {"alerts": [rule]}, "revision": revision}
    res = client.patch("/api/settings", json=body)
    assert res.status_code == 200, res.text


@pytest.mark.parametrize("enabled", [True, False])
def test_preview_tells_how_many_rows_match_now(client, enabled):
    # 止めてあるルールも、動かしたときの結果を返す
    rule = _rule(level="critical", message="期限が近いです", enabled=enabled)
    res = _preview(client, rule)
    assert res.status_code == 200, res.text
    body = res.json()
    alert = body.pop("alert")
    assert body == {"rows": 4, "matches": 2, "min": 0, "max": 14, "problem": None}
    assert (alert["view"], alert["column"], alert["level"]) == (
        "expiring",
        "days_left",
        "critical",
    )
    assert (alert["message"], alert["count"]) == ("期限が近いです", 2)


@pytest.mark.parametrize("op", [">", ">=", "<", "<=", "==", "!="])
def test_preview_and_the_real_alert_agree(client, monkeypatch, op):
    monkeypatch.setattr(
        client.app.state.view_service,
        "_fetch",
        lambda sql, params: (["days_left"], [(value,) for value in VALUES]),
    )
    rule = _rule(op=op, value=2)
    preview = _preview(client, rule).json()
    _save(client, rule)
    client.get("/api/views/expiring")
    assert client.get("/api/alerts").json()["alerts"] == [preview["alert"]]
    assert preview["matches"] == preview["alert"]["count"]
    # 範囲には、画面に出せない NaN・無限大を入れない
    assert (preview["min"], preview["max"]) == (0, 14)
    assert preview["problem"] is None


def test_preview_saves_nothing_and_notifies_nobody(client, sent):
    rule = _rule(notify=["console"])
    _save(client, rule)  # 使っているルールも、試し見をきっかけに発火しない
    before = client.get("/api/settings").json()
    assert _preview(client, rule).json()["matches"] == 2
    assert client.get("/api/settings").json() == before
    assert client.get("/api/alerts").json() == {"alerts": []}
    assert sent == []


@pytest.mark.parametrize(
    ("rule", "problem"),
    [
        pytest.param(
            _rule(column="days"),
            "「days」という列がないため、このアラートは出ません",
            id="無い列",
        ),
        pytest.param(
            _rule(column="name"),
            "「品名」の列に今は数値がないため、このアラートは出ません",
            id="文字の列(見出しで示す)",
        ),
        pytest.param(_rule(view="none"), None, id="まだ行が無いだけ"),
    ],
)
def test_preview_says_when_the_rule_cannot_fire(client, rule, problem):
    body = _preview(client, rule).json()
    assert body["problem"] == problem
    assert (body["matches"], body["min"], body["max"]) == (0, None, None)
    assert body["alert"]["count"] == 0


@pytest.mark.parametrize(
    ("rule", "status", "code", "text"),
    [
        (_rule(view="gone"), 404, "VIEW_NOT_FOUND", "gone"),
        (_rule(op="~"), 422, "INVALID_PAYLOAD", "op"),
        ({"view": "expiring", "op": "<"}, 422, "INVALID_PAYLOAD", "column"),
        (_rule(view="broken"), 500, "QUERY_EXECUTION_ERROR", "ref="),
    ],
)
def test_preview_errors_look_like_every_other_error(client, rule, status, code, text):
    res = _preview(client, rule)
    assert res.status_code == status
    assert res.json()["detail"]["code"] == code
    assert text in res.json()["detail"]["message"]


def test_preview_is_an_admin_feature():
    config = MonitorConfig(views={"expiring": ViewDef(query="SELECT 1 AS days_left")})
    settings = AppSettings(database_url="sqlite://", api_key="user-key-123456789")
    client = TestClient(create_app(config, settings))
    assert _preview(client, _rule()).status_code == 401
    key = {"X-API-Key": "user-key-123456789"}
    assert _preview(client, _rule(), **key).json()["matches"] == 1
