"""画面での設定の編集(/settings・/api/settings)のテスト。

config.py の設定に画面で変えた差分を重ね、DB(_settings 表)に保存して、サーバーを
止めずに反映する。保存の前の点検(monitor-app check と同じ判定と、画面から入れた SQL・
表示形式の制限)と、管理の機能の認証(管理者の鍵・API キー・この PC だけ・CSRF)も確かめる。
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from monitor_app import (
    AlertDisplay,
    AlertRule,
    ChartDef,
    DashboardCard,
    DashboardConfig,
    KioskConfig,
    KpiCard,
    MonitorConfig,
    TableDef,
    ViewDef,
)
from monitor_app.api.routers.views import _sse_event_stream
from monitor_app.db.engine import Database
from monitor_app.db.settings_store import SettingsStore
from monitor_app.main import CONFIG_REVISION_HEADER, create_app
from monitor_app.services import settings_service
from monitor_app.services.alert_scheduler import AlertScheduler
from monitor_app.settings.overrides import (
    apply_overrides,
    diff_patch,
    merge_patch,
)
from monitor_app.settings.runtime import AppSettings

_RULE = {"view": "hot", "column": "temp", "op": ">", "value": 60}


def _config(**extra) -> MonitorConfig:
    values = {
        "tables": {
            "readings": TableDef(
                columns={"id": "int", "line": "str", "temp": "float"},
                primary_key="id",
            )
        },
        "views": {
            "latest": ViewDef(query="SELECT * FROM readings", title="最新"),
            "hot": ViewDef(
                query="SELECT line, temp FROM readings WHERE temp > 50", title="高温"
            ),
        },
        "kpis": {"count": KpiCard(title="件数", query="SELECT COUNT(*) FROM readings")},
    }
    values.update(extra)
    return MonitorConfig(**values)


def _app(config: MonitorConfig | None = None, **settings_kw):
    settings_kw.setdefault("database_url", "sqlite://")
    return create_app(config or _config(), AppSettings(**settings_kw))


def _load(client: TestClient, **headers) -> dict:
    res = client.get("/api/settings", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _save(client: TestClient, body: dict, settings: dict, **headers):
    return client.put(
        "/api/settings",
        json={"settings": settings, "revision": body["revision"]},
        headers=headers,
    )


def _patch(client: TestClient, change: dict, revision: str | None = None, **headers):
    revision = revision or _load(client)["revision"]
    return client.patch(
        "/api/settings",
        json={"settings": change, "revision": revision},
        headers=headers,
    )


def _stored(app) -> dict | None:
    with app.state.db.engine.connect() as conn:
        if not inspect(conn).has_table("_settings"):
            return None
        row = conn.execute(text("SELECT value FROM _settings")).fetchone()
    return json.loads(row[0]) if row else None


# ---------------------------------------------------------------------------
# 差分(JSON Merge Patch)
# ---------------------------------------------------------------------------
def test_diff_and_merge_patch_round_trip():
    base = {"a": 1, "views": {"x": {"title": "X", "chart": {"ucl": 1}}}, "list": [1, 2]}
    desired = {"a": 2, "views": {"x": {"title": "X", "chart": None}, "y": {"t": 1}}}
    patch = diff_patch(base, desired)
    assert patch == {
        "a": 2,
        "views": {"x": {"chart": None}, "y": {"t": 1}},
        "list": None,
    }
    assert merge_patch(base, patch) == {
        "a": 2,
        "views": {"x": {"title": "X"}, "y": {"t": 1}},
    }
    assert base["views"]["x"]["chart"] == {"ucl": 1}  # 元の値は変えない
    assert diff_patch(base, base) == {}


def test_apply_overrides_only_touches_editable_fields():
    base = _config()
    patch = {
        "views": {"latest": {"title": "ライン別"}},
        "tables": {"readings": None},  # 編集できない項目は無視する
        "favicon_path": "../../etc/passwd",
    }
    config = apply_overrides(base, patch)
    assert config.views["latest"].title == "ライン別"
    assert config.views["latest"].query == "SELECT * FROM readings"
    assert config.tables == base.tables
    assert config.favicon_path == base.favicon_path
    assert base.views["latest"].title == "最新"
    assert apply_overrides(base, None) is base


# ---------------------------------------------------------------------------
# 読み込み・保存・反映
# ---------------------------------------------------------------------------
def test_get_returns_settings_candidates_and_columns():
    client = TestClient(_app())
    body = _load(client)
    assert body["settings"]["views"]["latest"]["title"] == "最新"
    assert body["config_py"] == body["settings"]
    assert body["customized"] is False
    assert body["tables"] == ["readings"]
    assert [c["name"] for c in body["notify_channels"]] == [
        "console",
        "webhook",
        "email",
    ]
    assert body["view_columns"]["hot"] == ["line", "temp"]
    assert "tables" not in body["settings"] and "sources" not in body["settings"]


def test_save_stores_only_the_difference_and_applies_without_restart():
    app = _app()
    client = TestClient(app)
    client.post("/api/ingest/readings", json={"id": 1, "line": "A", "temp": 70})
    body = _load(client)
    before = client.get("/api/views/latest").headers[CONFIG_REVISION_HEADER]
    settings = body["settings"]
    settings["views"]["latest"]["title"] = "ライン別の最新"
    settings["views"]["hot"]["chart"] = {"x": "line", "y": "temp", "ucl": 80}
    res = _save(client, body, settings)
    assert res.status_code == 200, res.text
    assert res.json()["customized"] is True
    assert _stored(app) == {
        "views": {
            "latest": {"title": "ライン別の最新"},
            "hot": {
                "chart": {
                    "type": "line",
                    "x": "line",
                    "y": "temp",
                    "ucl": 80.0,
                }
            },
        }
    }
    # サーバーを止めずに反映される(ビューのキャッシュも捨てる)
    view = client.get("/api/views/latest")
    assert view.json()["title"] == "ライン別の最新"
    assert view.headers[CONFIG_REVISION_HEADER] != before
    assert "ライン別の最新" in client.get("/table/latest").text
    assert app.state.config.views["hot"].chart.ucl == 80
    assert app.state.services.config_revision == view.headers[CONFIG_REVISION_HEADER]


def test_saved_settings_survive_restart_and_config_py_edits_still_apply(tmp_path):
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    client = TestClient(_app(database_url=url))
    body = _load(client)
    body["settings"]["views"]["latest"]["title"] = "画面で変えた"
    assert _save(client, body, body["settings"]).status_code == 200

    # config.py で別の項目を変えて再起動: 画面の変更と config.py の変更の両方が効く
    edited = _config()
    edited.views["hot"] = ViewDef(
        query="SELECT * FROM readings", title="config.py で変えた"
    )
    app = _app(edited, database_url=url)
    assert app.state.config.views["latest"].title == "画面で変えた"
    assert app.state.config.views["hot"].title == "config.py で変えた"
    again = _load(TestClient(app))
    assert again["customized"] is True
    assert again["config_py"]["views"]["latest"]["title"] == "最新"


def test_overrides_that_no_longer_fit_config_py_fall_back_with_a_notice(tmp_path):
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    client = TestClient(_app(database_url=url))
    body = _load(client)
    body["settings"]["views"]["hot"]["title"] = "高温(画面)"
    assert _save(client, body, body["settings"]).status_code == 200

    # config.py から hot を消して再起動: 差分を重ねられないので config.py だけで動く
    shrunk = _config(views={"latest": ViewDef(query="SELECT * FROM readings")})
    app = _app(shrunk, database_url=url)
    assert list(app.state.config.views) == ["latest"]
    body = _load(TestClient(app))
    assert "config.py の設定だけで動いています" in body["load_error"]
    # 保存すれば今の画面の内容に置き換わり、知らせは消える
    res = _save(TestClient(app), body, body["settings"])
    assert res.status_code == 200
    assert res.json()["load_error"] is None
    assert res.json()["customized"] is False


def _store(url: str, patch: object) -> None:
    db = Database(url)
    SettingsStore(db).save("ui", patch, "ui@127.0.0.1")
    db.dispose()


def test_difference_stored_by_2_7_0_loads_the_same(tmp_path):
    # 2.7.0 が保存した形(cards・kpis・enabled などの、後から増えた項目が無い)
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    rule = {
        "view": "hot",
        "column": "temp",
        "op": ">",
        "value": 80.0,
        "level": "critical",
        "message": "高温です",
        "notify": ["console"],
    }
    chart = {"type": "line", "x": "line", "y": "temp", "ucl": 80.0}
    _store(
        url,
        {
            "app_title": "ライン 1",
            "views": {
                "latest": {"title": "変えた", "chart": chart},
                "hot": {"group": "G"},
            },
            "kpis": {"count": {"unit": "件"}},
            "alerts": [rule],
            "kiosk": {"views": ["hot"], "rotate_seconds": 30, "theme": "light"},
            "dashboard": {"views": ["latest"], "columns": 2},
        },
    )
    app = _app(database_url=url)
    views = _config().views
    views["latest"].title = "変えた"
    views["latest"].chart = ChartDef(**chart)
    views["hot"].group = "G"
    kpis = _config().kpis
    kpis["count"].unit = "件"
    expected = _config(
        app_title="ライン 1",
        views=views,
        kpis=kpis,
        alerts=[AlertRule(**rule)],
        kiosk=KioskConfig(views=["hot"], rotate_seconds=30, theme="light"),
        dashboard=DashboardConfig(views=["latest"], columns=2),
    )
    assert app.state.config == expected
    assert _load(TestClient(app))["load_error"] is None


def _two_views(**extra) -> MonitorConfig:
    """hot・latest の両方にグラフがあり、KPI からも hot へ飛ぶ config.py。"""
    chart = ChartDef(x="line", y="temp")
    values = {
        "views": {
            "latest": ViewDef(query="SELECT * FROM readings", chart=chart),
            "hot": ViewDef(query="SELECT line, temp FROM readings", chart=chart),
        },
        "kpis": {
            "count": KpiCard(title="件数", query="SELECT 1", link_view="latest"),
            "max": KpiCard(title="最高", query="SELECT 2"),
        },
        "kiosk": KioskConfig(),
        **extra,
    }
    return _config(**values)


def test_what_config_py_lost_is_dropped_and_the_rest_stays(tmp_path):
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    client = TestClient(_app(_two_views(), database_url=url))
    rule = {"column": "temp", "op": ">", "value": 1}
    saved = _patch(
        client,
        {
            "app_title": "ライン 1",
            "views": {
                "hot": {"title": "高温(画面)"},
                "latest": {"title": "最新(画面)"},
            },
            "kpis": {
                "count": {"link_view": "hot", "unit": "件"},
                "max": {"unit": "度"},
            },
            "alerts": [{"view": "hot", **rule}, {"view": "latest", **rule}],
            "kiosk": {"views": ["hot", "latest"]},
            "dashboard": {"views": ["hot", "latest"], "cards": [{"view": "hot"}]},
        },
    ).json()

    # config.py から hot と KPI の max を消して再起動
    shrunk = _two_views()
    del shrunk.views["hot"], shrunk.kpis["max"]
    app = _app(shrunk, database_url=url)
    config = app.state.config
    assert config.app_title == "ライン 1"
    assert config.views["latest"].title == "最新(画面)"
    assert config.kpis["count"].unit == "件"
    assert config.kpis["count"].link_view == "latest"  # config.py の値に戻る
    assert [r.view for r in config.alerts] == ["latest"]
    assert config.kiosk.views == ["latest"]
    assert config.dashboard.views == ["latest"]
    notice = _load(TestClient(app))["load_error"]
    assert "だけで動いています" not in notice
    for part in (
        "ビュー 'hot'",
        "KPI 'max'",
        "ビュー 'hot' のアラート",
        "大型表示のビュー 'hot'",
        "ダッシュボードのグラフ 'hot'",
        "KPI 'count' を押すと開くビュー 'hot'",
    ):
        assert part in notice

    # 保存した内容は書き換えないので、config.py を元に戻せば全部が戻る
    app = _app(_two_views(), database_url=url)
    again = _load(TestClient(app))
    assert again["settings"] == saved["settings"]
    assert again["load_error"] is None


@pytest.mark.parametrize(
    ("patch", "check"),
    [
        pytest.param(
            {"views": {"latest": {"chart": {"ucl": 80}}}},
            lambda c: c.views["latest"].chart is None,
            id="グラフが無くなった",
        ),
        pytest.param(
            {"dashboard": {"views": ["latest"], "columns": 1}},
            lambda c: c.dashboard == DashboardConfig(views=["hot"], columns=1),
            id="選んだグラフが 1 つも残らなければ config.py の値",
        ),
        pytest.param(
            {"kiosk": {"views": ["gone"], "theme": "light"}},
            lambda c: c.kiosk == KioskConfig(views=["hot"], theme="light"),
            id="選んだ大型表示のビューが 1 つも残らなければ config.py の値",
        ),
        pytest.param(
            {"alerts": [{"view": "gone", "column": "temp", "op": ">", "value": 1}]},
            lambda c: c.alerts == [AlertRule(**_RULE)],
            id="アラートが 1 つも残らなければ config.py のアラート",
        ),
    ],
)
def test_a_part_that_lost_everything_returns_to_config_py(tmp_path, patch, check):
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    _store(url, {"app_title": "ライン 1", **patch})
    config = _two_views(
        kiosk=KioskConfig(views=["hot"]),
        dashboard=DashboardConfig(views=["hot"]),
        alerts=[AlertRule(**_RULE)],
    )
    config.views["latest"].chart = None
    app = _app(config, database_url=url)
    assert app.state.config.app_title == "ライン 1"
    assert check(app.state.config)
    assert "外して動いています" in _load(TestClient(app))["load_error"]


@pytest.mark.parametrize(
    "patch",
    [
        # 画面で消したビューを、後から config.py のアラートが使い始めた
        {"views": {"hot": None}, "app_title": "x"},
        {"views": {"gone": {"title": "x"}}, "alerts": "x"},  # 壊れた内容
        {"views": {"gone": {"title": 1}}, "app_title": "x"},
        {"views": [], "app_title": "x"},
    ],
)
def test_a_difference_that_cannot_be_repaired_leaves_config_py_alone(tmp_path, patch):
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    _store(url, patch)
    config = _config(alerts=[AlertRule(view="hot", column="temp", op=">", value=60)])
    app = _app(config, database_url=url)
    assert app.state.config == config
    assert "config.py の設定だけで動いています" in _load(TestClient(app))["load_error"]


def test_saving_the_config_py_values_removes_the_stored_difference():
    app = _app()
    client = TestClient(app)
    body = _load(client)
    body["settings"]["app_title"] = "ライン 1"
    assert _save(client, body, body["settings"]).status_code == 200
    body = _load(client)
    body["settings"]["app_title"] = "Monitor App"
    res = _save(client, body, body["settings"])
    assert res.json()["customized"] is False
    assert _stored(app) is None


def test_patch_changes_only_what_it_names():
    app = _app()
    client = TestClient(app)
    assert _patch(client, {"app_title": "ライン 1"}).status_code == 200
    change = {"dashboard": {"columns": 2, "cards": [{"view": "hot", "width": "wide"}]}}
    res = _patch(client, change)
    assert res.status_code == 200, res.text
    assert res.json() == _load(client)
    assert app.state.config.app_title == "ライン 1"
    assert app.state.config.dashboard == DashboardConfig(
        columns=2, cards=[DashboardCard(view="hot", width="wide")]
    )
    assert _stored(app) == {
        "app_title": "ライン 1",
        "dashboard": {
            "columns": 2,
            "cards": [
                {"view": "hot", "hidden": False, "as_table": False, "width": "wide"}
            ],
        },
    }


def test_patch_null_deletes_and_a_list_replaces_the_list():
    config = _config(alerts=[AlertRule(view="hot", column="temp", op=">", value=60)])
    app = _app(config)
    client = TestClient(app)
    rule = {"view": "latest", "column": "temp", "op": "<", "value": 0}
    res = _patch(client, {"views": {"hot": None}, "alerts": [rule]})
    assert res.status_code == 200, res.text
    assert list(app.state.config.views) == ["latest"]
    assert [r.view for r in app.state.config.alerts] == ["latest"]


@pytest.mark.parametrize("name", ["tables", "favicon_path", "app_titel"])
def test_patch_refuses_what_the_screen_cannot_change(name):
    app = _app()
    client = TestClient(app)
    res = _patch(client, {"app_title": "x", name: "y"})
    assert res.status_code == 422
    assert res.json()["detail"]["code"] == "INVALID_SETTINGS"
    [issue] = res.json()["issues"]
    assert f"'{name}'" in issue["message"] and issue["blocking"] is True
    assert app.state.config.app_title == "Monitor App"
    assert _stored(app) is None


def test_patch_needs_the_current_revision():
    client = TestClient(_app())
    old = _load(client)["revision"]
    assert _patch(client, {"app_title": "A"}, old).status_code == 200
    res = _patch(client, {"app_title": "B"}, old)
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "STALE_SETTINGS"
    res = client.patch("/api/settings", json={"settings": {"app_title": "B"}})
    assert res.status_code == 422
    assert _load(client)["settings"]["app_title"] == "A"


def test_put_without_the_layout_as_older_clients_send_it_means_the_defaults():
    config = _config(
        dashboard=DashboardConfig(columns=2, cards=[DashboardCard(view="hot")])
    )
    app = _app(config)
    client = TestClient(app)
    body = _load(client)
    body["settings"]["dashboard"] = {"views": [], "columns": 2}
    res = _save(client, body, body["settings"])
    assert res.status_code == 200, res.text
    assert app.state.config.dashboard == DashboardConfig(columns=2)


def test_put_without_the_alert_keys_as_older_clients_send_it_means_the_defaults():
    config = _config(
        alerts=[AlertRule(**_RULE, enabled=False)],
        alert_display=AlertDisplay(info="off", blink=False),
    )
    app = _app(config)
    client = TestClient(app)
    body = _load(client)
    del body["settings"]["alert_display"], body["settings"]["alerts"][0]["enabled"]
    res = _save(client, body, body["settings"])
    assert res.status_code == 200, res.text
    assert app.state.config.alert_display == AlertDisplay()
    assert app.state.config.alerts == [AlertRule(**_RULE)]


def test_alert_display_is_changed_field_by_field_and_survives_a_restart(tmp_path):
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    config = _config(alert_display=AlertDisplay(warning="summary"))
    client = TestClient(_app(config, database_url=url))
    res = _patch(client, {"alert_display": {"info": "off", "blink": False}})
    assert res.status_code == 200, res.text
    app = _app(config, database_url=url)
    expected = AlertDisplay(warning="summary", info="off", blink=False)
    assert app.state.config.alert_display == expected
    assert _stored(app) == {"alert_display": {"info": "off", "blink": False}}


@pytest.mark.parametrize("value", ["nan", "inf", "-Infinity"])
@pytest.mark.parametrize(
    ("change", "where"),
    [
        (lambda v: {"alerts": [{**_RULE, "value": v}]}, "alerts → 0 → value"),
        (lambda v: {"kpis": {"count": {"target": v}}}, "kpis → count → target"),
        (
            lambda v: {
                "views": {"hot": {"chart": {"x": "line", "y": "temp", "ucl": v}}}
            },
            "views → hot → chart → ucl",
        ),
    ],
)
def test_a_number_that_json_cannot_say_is_refused(change, where, value):
    app = _app()
    client = TestClient(app)
    res = _patch(client, {"app_title": "A", **change(value)})
    assert res.status_code == 422
    [issue] = res.json()["issues"]
    assert issue["message"] == f"{where}: 数値を指定してください(指定値: {value!r})"
    assert _stored(app) is None
    assert _load(client)["settings"]["app_title"] != "A"


def test_a_nan_that_2_7_0_saved_does_not_lock_the_settings_page(tmp_path):
    """2.7.0 は保存してしまい、その後は設定ページを開けなくなった。"""
    url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    _store(url, {"alerts": [{**_RULE, "value": float("nan")}]})
    client = TestClient(_app(database_url=url))
    body = _load(client)
    assert "config.py の設定だけで動いています" in body["load_error"]
    assert _save(client, body, body["settings"]).json()["load_error"] is None


def test_critical_alerts_cannot_be_hidden():
    client = TestClient(_app())
    res = _patch(client, {"alert_display": {"critical": "off"}})
    assert res.status_code == 422
    [issue] = res.json()["issues"]
    assert issue["message"].startswith("alert_display → critical")
    assert issue["blocking"] is True


def test_an_alert_is_switched_off_and_on_without_a_restart():
    client = TestClient(_app(_config(alerts=[AlertRule(**_RULE)])))
    rows = [{"id": 1, "line": "A", "temp": 90}]
    client.post("/api/ingest/readings", json=rows)

    def alerts() -> int:
        client.get("/api/views/hot")
        return len(client.get("/api/alerts").json()["alerts"])

    assert alerts() == 1
    for enabled in (False, True):
        res = _patch(client, {"alerts": [{**_RULE, "enabled": enabled}]})
        assert res.status_code == 200, res.text
        assert alerts() == int(enabled)


def test_reset_returns_to_config_py():
    app = _app()
    client = TestClient(app)
    body = _load(client)
    body["settings"]["views"]["latest"]["title"] = "変えた"
    body = _save(client, body, body["settings"]).json()
    res = client.delete("/api/settings", params={"revision": body["revision"]})
    assert res.status_code == 200
    assert res.json()["customized"] is False
    assert client.get("/api/views/latest").json()["title"] == "最新"
    assert _stored(app) is None


def _edit_data(client: TestClient) -> dict:
    """ダッシュボードの編集の画面に渡している JSON。"""
    html = client.get("/?edit=1").text
    return json.loads(re.search(r'id="edit-data"[^>]*>(.*?)</script>', html, re.S)[1])


def test_first_layout_of_the_editor_is_the_one_in_config_py():
    first = DashboardConfig(columns=2, cards=[DashboardCard(view="hot", width="wide")])
    client = TestClient(_app(_config(dashboard=first)))
    change = {"columns": 1, "cards": [{"view": "latest"}], "kpis": [{"kpi": "count"}]}
    assert _patch(client, {"app_title": "A", "dashboard": change}).status_code == 200

    edit = _edit_data(client)
    assert [card["view"] for card in edit["layout"]["cards"]] == ["latest", "hot"]
    assert [card["view"] for card in edit["first"]["cards"]] == ["hot", "latest"]


def test_first_layout_of_the_editor_leaves_out_a_view_deleted_on_the_screen():
    """config.py の dashboard.views に、設定ページで消したビューの名前が残っている。"""
    chart = ChartDef(x="line", y="temp")
    views = {
        name: ViewDef(query="SELECT line, temp FROM readings", chart=chart)
        for name in ("hot", "latest")
    }
    config = _config(views=views, dashboard=DashboardConfig(views=list(views)))
    client = TestClient(_app(config))
    change = {"views": {"hot": None}, "dashboard": {"views": [], "columns": 1}}
    assert _patch(client, change).status_code == 200

    first = _edit_data(client)["first"]
    assert [card["view"] for card in first["cards"]] == ["latest"]


def test_stale_revision_is_refused():
    client = TestClient(_app())
    body = _load(client)
    first = dict(body["settings"], app_title="A")
    assert _save(client, body, first).status_code == 200
    second = dict(body["settings"], app_title="B")  # 古い版のまま保存しようとする
    res = _save(client, body, second)
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "STALE_SETTINGS"
    assert _load(client)["settings"]["app_title"] == "A"
    res = client.delete("/api/settings", params={"revision": body["revision"]})
    assert res.status_code == 409


def test_audit_log_records_settings_changes():
    app = _app(audit_enabled=True)
    client = TestClient(app)
    body = _load(client)
    body["settings"]["app_title"] = "監査"
    assert _save(client, body, body["settings"]).status_code == 200
    entries = client.get("/api/audit", params={"table": "_settings"}).json()["entries"]
    assert entries[0]["action"] == "update"
    assert entries[0]["after"] == {"app_title": "監査"}
    assert entries[0]["actor"].startswith("anon@")


# ---------------------------------------------------------------------------
# 点検
# ---------------------------------------------------------------------------
def test_sql_errors_block_saving_and_keep_the_running_config():
    app = _app()
    client = TestClient(app)
    body = _load(client)
    body["settings"]["views"]["latest"]["query"] = "SELECT * FROM readngs"
    res = _save(client, body, body["settings"])
    assert res.status_code == 422
    issue = res.json()["issues"][0]
    assert issue["code"] == "sql-error"
    assert "readings" in issue["hint"]
    assert app.state.config.views["latest"].query == "SELECT * FROM readings"
    assert _stored(app) is None


def test_validation_errors_are_reported_in_japanese():
    client = TestClient(_app())
    body = _load(client)
    body["settings"]["alerts"] = [
        {"view": "missing", "column": "temp", "op": ">", "value": 1}
    ]
    res = client.post("/api/settings/check", json={"settings": body["settings"]})
    assert res.status_code == 200
    payload = res.json()
    assert payload["ok"] is False
    assert any("missing" in i["message"] for i in payload["issues"])


def test_alert_column_mismatch_is_an_error_and_check_returns_columns():
    client = TestClient(_app())
    body = _load(client)
    settings = body["settings"]
    settings["views"]["new_view"] = {"query": "SELECT line AS ライン FROM readings"}
    settings["alerts"] = [{"view": "hot", "column": "tmp", "op": ">", "value": 80}]
    payload = client.post("/api/settings/check", json={"settings": settings}).json()
    codes = {i["code"] for i in payload["issues"]}
    assert "alert-column" in codes
    assert payload["view_columns"]["new_view"] == ["ライン"]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT 1; DELETE FROM readings",
        "SELECT $$x$$; COMMIT; DELETE FROM readings",
        "SELECT ';' AS sep FROM readings",
        "SELECT 1 --1; COMMIT; DELETE FROM readings; COMMIT",
    ],
)
def test_multiple_statements_from_the_screen_are_refused(query):
    client = TestClient(_app())
    body = _load(client)
    body["settings"]["views"]["latest"]["query"] = query
    res = _save(client, body, body["settings"])
    assert res.status_code == 422
    assert "sql-multiple-statements" in {i["code"] for i in res.json()["issues"]}


def test_trailing_semicolons_are_fine():
    client = TestClient(_app())
    body = _load(client)
    body["settings"]["views"]["latest"]["query"] = "SELECT line FROM readings;  "
    res = _save(client, body, body["settings"])
    assert res.status_code == 200, res.text
    assert res.json()["settings"]["views"]["latest"]["query"] == (
        "SELECT line FROM readings"
    )


@pytest.mark.parametrize(
    ("fmt", "ok"),
    [
        ("{:.1f} %", True),
        ("{:,.0f}", True),
        ("{0:.2f}", True),
        ("{0.__class__}", False),
        ("{0[0]}", False),
        ("{:{width}}", False),
        ("{}{}", False),
        ("{!r}", False),
    ],
)
def test_kpi_formats_from_the_screen_only_format_the_value(fmt, ok):
    client = TestClient(_app())
    body = _load(client)
    body["settings"]["kpis"]["count"]["format"] = fmt
    payload = client.post("/api/settings/check", json={"settings": body["settings"]})
    codes = {i["code"] for i in payload.json()["issues"]}
    assert ("kpi-format-fields" not in codes) is ok


@pytest.mark.parametrize("name", ["a/b", "x,y", " lead", "", "q?"])
def test_new_view_names_must_be_safe_for_urls(name):
    client = TestClient(_app())
    body = _load(client)
    body["settings"]["views"][name] = {"query": "SELECT * FROM readings"}
    payload = client.post("/api/settings/check", json={"settings": body["settings"]})
    assert "invalid-name" in {i["code"] for i in payload.json()["issues"]}


def test_config_py_is_trusted_even_if_the_screen_would_refuse_the_same():
    # config.py に書いた名前と SQL(サーバーの管理者が書いたもの)は画面の制限の対象外
    config = _config(
        views={"odd?": ViewDef(query="SELECT 'a\\' AS v FROM readings")},  # 'a\'
        kpis={"k,1": KpiCard(title="K", query="SELECT 1", format="{0.real:.0f}")},
    )
    client = TestClient(_app(config))
    body = _load(client)
    codes = {i["code"] for i in body["issues"]}
    refused = {"sql-multiple-statements", "kpi-format-fields", "invalid-name"}
    assert not codes & refused
    body["settings"]["app_title"] = "x"
    assert _save(client, body, body["settings"]).status_code == 200


# ---------------------------------------------------------------------------
# 前からあるエラーは保存を止めない
# ---------------------------------------------------------------------------
_BAD_RULE = {"view": "hot", "column": "tmp", "op": ">", "value": 60}


def _broken_app():
    """config.py に、実行できない SQL のビューと、無い列を使うグラフ・アラートがある。"""
    config = _config(alerts=[AlertRule(**_RULE), AlertRule(**_BAD_RULE)])
    config.views["old"] = ViewDef(query="SELECT nope FROM readings")
    config.views["latest"].chart = ChartDef(x="line", y="humidity")
    return _app(config)


def _errors(res) -> list[tuple[str, bool]]:
    issues = res.json()["issues"]
    return [(i["code"], i["blocking"]) for i in issues if i["level"] == "error"]


KNOWN_ERRORS = [("sql-error", False), ("chart-column", False), ("alert-column", False)]


def test_errors_that_were_there_before_do_not_stop_a_save():
    app = _broken_app()
    client = TestClient(app)
    res = _patch(client, {"app_title": "ライン 1"})
    assert res.status_code == 200, res.text
    assert _errors(res) == KNOWN_ERRORS
    assert res.json() == _load(client)
    body = res.json()
    body["settings"]["views"]["old"]["title"] = "古いビュー"  # 壊れたビューの題名
    assert _save(client, body, body["settings"]).status_code == 200
    assert app.state.config.app_title == "ライン 1"
    assert app.state.config.views["old"].title == "古いビュー"


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"alerts": [_BAD_RULE]}, id="上のルールを消して番号がずれる"),
        pytest.param({"alerts": [_BAD_RULE, _RULE, _RULE]}, id="並べ替えて足す"),
        pytest.param({"alerts": [{**_BAD_RULE, "value": 99}]}, id="値を変える"),
        pytest.param(
            {
                "views": {
                    "latest": {"query": "SELECT line, temp FROM readings"},
                    "hot": {"query": "SELECT line, temp, id FROM readings"},
                }
            },
            id="ビューの列の一覧が変わる",
        ),
    ],
)
def test_an_old_error_is_recognised_when_its_message_changes(change):
    client = TestClient(_broken_app())
    res = _patch(client, change)
    assert res.status_code == 200, res.text
    assert _errors(res) == KNOWN_ERRORS


@pytest.mark.parametrize(
    ("change", "added"),
    [
        pytest.param(
            {"alerts": [_RULE, _BAD_RULE, _BAD_RULE]},
            "alert-column",
            id="同じ無い列を見るルールをもう 1 つ足す",
        ),
        pytest.param(
            {"views": {"old": {"query": "SELECT 1 FROM missing"}}},
            "sql-error",
            id="壊れたビューを別の書き方で壊す",
        ),
        pytest.param(
            {"views": {"old": {"query": "SELECT nope, line FROM readings"}}},
            "sql-error",
            id="別の SQL でも DB の文言は同じ",
        ),
        pytest.param(
            {"views": {"hot": {"query": "SELECT line FROM readings"}}},
            "alert-column",
            id="ルールが見ている列を SQL から消す",
        ),
    ],
)
def test_an_error_that_the_save_adds_stops_it(change, added):
    app = _broken_app()
    before = app.state.config
    client = TestClient(app)
    for res in (
        _patch(client, change),
        _save(client, _load(client), merge_patch(_load(client)["settings"], change)),
    ):
        assert res.status_code == 422
        assert res.json()["detail"]["code"] == "INVALID_SETTINGS"
        assert [code for code, blocking in _errors(res) if blocking] == [added]
    assert app.state.config is before
    assert _stored(app) is None


def test_a_rule_on_a_missing_column_is_kept_only_while_it_is_off():
    client = TestClient(_app())
    res = _patch(client, {"alerts": [{**_BAD_RULE, "enabled": False}]})
    assert res.status_code == 200, res.text
    [issue] = res.json()["issues"]
    assert (issue["level"], issue["code"]) == ("warning", "alert-column")
    res = _patch(client, {"alerts": [_BAD_RULE]})
    assert res.status_code == 422
    assert _errors(res) == [("alert-column", True)]


def test_check_tells_what_would_stop_the_save():
    client = TestClient(_broken_app())
    settings = _load(client)["settings"]
    res = client.post("/api/settings/check", json={"settings": settings})
    assert _errors(res) == KNOWN_ERRORS
    settings["alerts"].append({**_RULE, "column": "lien"})
    res = client.post("/api/settings/check", json={"settings": settings})
    assert _errors(res) == [*KNOWN_ERRORS, ("alert-column", True)]


def test_a_view_that_nobody_has_stops_a_save_even_next_to_old_errors():
    client = TestClient(_broken_app())
    res = _patch(client, {"alerts": [{**_RULE, "view": "missing"}]})
    assert res.status_code == 422
    assert _errors(res) == [("invalid-setting", True)]


def test_unknown_names_in_the_layout_are_only_warnings():
    client = TestClient(_app())
    res = _patch(client, {"dashboard": {"cards": [{"view": "latst"}]}})
    assert res.status_code == 200, res.text
    [issue] = res.json()["issues"]
    assert (issue["level"], issue["code"]) == ("warning", "dashboard-unknown-name")
    assert "'latest'" in issue["hint"]


def test_the_running_settings_are_checked_again_only_after_an_error(monkeypatch):
    checked = []
    original = settings_service.check_ui_settings

    def spy(config, settings):
        checked.append(config)
        return original(config, settings)

    monkeypatch.setattr(settings_service, "check_ui_settings", spy)
    client = TestClient(_app())
    assert _patch(client, {"app_title": "x"}).status_code == 200
    assert len(checked) == 2  # _patch が版を読む GET と、保存
    checked.clear()
    client = TestClient(_broken_app())
    _load(client)
    assert len(checked) == 1  # 今の設定そのものの点検


# ---------------------------------------------------------------------------
# アラートの差し替え
# ---------------------------------------------------------------------------
def test_first_alert_added_on_the_screen_starts_the_scheduler():
    app = _app()
    with TestClient(app) as client:
        services = app.state.services
        assert not any(isinstance(t, AlertScheduler) for t in services.background_tasks)
        body = _load(client)
        body["settings"]["alerts"] = [
            {"view": "hot", "column": "temp", "op": ">", "value": 80}
        ]
        assert _save(client, body, body["settings"]).status_code == 200
        schedulers = [
            t for t in services.background_tasks if isinstance(t, AlertScheduler)
        ]
        assert len(schedulers) == 1 and schedulers[0].running
        assert services.alert_engine.alert_views() == ["hot"]


def test_changing_a_threshold_reevaluates_with_the_new_rule():
    config = _config(alerts=[AlertRule(view="hot", column="temp", op=">", value=60)])
    app = _app(config)
    client = TestClient(app)
    client.post("/api/ingest/readings", json={"id": 1, "line": "A", "temp": 70})
    client.get("/api/views/hot")
    assert [a["message"] for a in client.get("/api/alerts").json()["alerts"]] == [
        "tempが 60 より大きい行があります"
    ]
    body = _load(client)
    body["settings"]["alerts"][0]["value"] = 90
    assert _save(client, body, body["settings"]).status_code == 200
    assert client.get("/api/alerts").json()["alerts"] == []  # 古いルールは解除
    client.get("/api/views/hot")
    assert client.get("/api/alerts").json()["alerts"] == []  # 70 は 90 を超えない
    assert app.state.services.background_tasks[0].interval == 2.0


def test_refresh_interval_change_updates_the_alert_scheduler():
    config = _config(alerts=[AlertRule(view="hot", column="temp", op=">", value=60)])
    app = _app(config)
    client = TestClient(app)
    body = _load(client)
    body["settings"]["refresh_interval_ms"] = 5000
    assert _save(client, body, body["settings"]).status_code == 200
    scheduler = app.state.services.background_tasks[0]
    assert isinstance(scheduler, AlertScheduler) and scheduler.interval == 5.0


def test_sse_stream_asks_the_page_to_reload_when_the_settings_change():
    app = _app()
    services = app.state.services
    revision = {"value": "a"}

    async def disconnected():
        return False

    async def collect():
        events = []
        stream = _sse_event_stream(
            services.view_service,
            services.alert_engine,
            "latest",
            0.01,
            disconnected,
            revision=lambda: revision["value"],
        )
        async for event in stream:
            events.append(event["event"])
            revision["value"] = "b"  # 最初のデータを送った後に設定が変わる
        return events

    assert asyncio.run(collect()) == ["message", "reload"]


def test_pages_carry_the_config_revision_and_admin_links():
    app = _app()
    html = TestClient(app).get("/").text
    revision = app.state.services.config_revision
    assert f'<meta name="monitor-config" content="{revision}">' in html
    assert 'href="/settings"' in html and 'href="/upload"' in html
    kiosk = TestClient(app).get("/kiosk").text
    assert f'<meta name="monitor-config" content="{revision}">' in kiosk


# ---------------------------------------------------------------------------
# 認証(管理の機能)
# ---------------------------------------------------------------------------
def test_no_keys_on_this_machine_only_allows_the_editor():
    client = TestClient(_app())  # 既定は 127.0.0.1 で待ち受け
    assert client.get("/api/settings").status_code == 200
    assert "settings-app" in client.get("/settings").text


@pytest.mark.parametrize(
    "settings_kw",
    [
        {"host": "0.0.0.0"},
        {"host": "127.0.0.1", "forwarded_allow_ips": "*"},
        {"host": "127.0.0.1", "root_path": "/monitor"},
    ],
)
def test_no_keys_when_exposed_disables_the_editor(settings_kw):
    client = TestClient(_app(**settings_kw))
    res = client.get("/api/settings")
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "ADMIN_DISABLED"
    page = client.get("/settings")
    assert page.status_code == 200
    assert "MONITOR_ADMIN_KEY" in page.text and "settings-app" not in page.text
    assert "?edit=1" not in page.text
    upload = client.post(
        "/api/upload/readings", files={"file": ("r.csv", b"id,line,temp\n1,A,1\n")}
    )
    assert upload.status_code == 403
    # ダッシュボードの編集は、道具も誤りの画面も見せず、いつものダッシュボードを出す
    for path in ("/", "/?edit=1"):
        page = client.get(path)
        assert page.status_code == 200
        assert "dashboard-config" in page.text and "edit-data" not in page.text
        assert "レイアウトを編集" not in page.text


def test_api_key_protects_the_editor_when_no_admin_key():
    client = TestClient(_app(api_key="user-key-123456789"))
    assert client.get("/api/settings").status_code == 401
    assert _patch(client, {"app_title": "x"}, "r").status_code == 401
    ok = client.get("/api/settings", headers={"X-API-Key": "user-key-123456789"})
    assert ok.status_code == 200
    page = client.get("/settings", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"] == "/login?next=/settings"
    client.post("/api/login", data={"key": "user-key-123456789", "next": "/settings"})
    assert client.get("/api/settings").status_code == 200


def test_admin_key_separates_admins_from_api_key_holders():
    app = _app(api_key="user-key-123456789", admin_key="admin-key-123456789")
    client = TestClient(app)
    user = {"X-API-Key": "user-key-123456789"}
    admin = {"X-API-Key": "admin-key-123456789"}
    assert client.get("/api/settings", headers=user).status_code == 401
    assert client.get("/api/settings", headers=admin).status_code == 200
    # 管理者の鍵は書き込みの API キーの代わりにもなる
    res = client.post(
        "/api/tables/readings", json={"line": "A", "temp": 1}, headers=admin
    )
    assert res.status_code == 201

    # API キーでログインしても管理の画面は開けない(管理者の鍵のログインへ)
    client.post("/api/login", data={"key": "user-key-123456789"})
    page = client.get("/settings", follow_redirects=False)
    assert page.headers["location"] == "/login?next=/settings"
    login = client.get("/login?next=/settings")
    assert "管理者用のキー" in login.text and 'value="/settings"' in login.text

    res = client.post(
        "/api/login",
        data={"key": "admin-key-123456789", "next": "/settings"},
        follow_redirects=False,
    )
    assert res.headers["location"] == "/settings"
    assert "monitor_admin_session" in client.cookies
    assert client.get("/settings").status_code == 200
    assert client.get("/api/settings").status_code == 200

    client.post("/api/logout")
    assert client.get("/api/settings").status_code == 401


def test_layout_editor_opens_from_the_dashboard_and_the_settings_page():
    client = TestClient(_app())
    for path in ("/", "/settings"):
        assert 'href="/?edit=1"' in client.get(path).text
    assert "edit-data" in client.get("/?edit=1").text
    for query in ("edit=", "edit=0", "edit=1x", "edit", "x=1"):
        assert "dashboard-config" in client.get(f"/?{query}").text
    # 並べるものが無ければ、編集へは誘わない
    empty = TestClient(_app(MonitorConfig()))
    assert "レイアウトを編集" not in empty.get("/").text


@pytest.mark.parametrize("protect_reads", [False, True])
def test_layout_editor_asks_for_the_admin_key_and_comes_back(protect_reads):
    app = _app(
        api_key="user-key-123456789",
        admin_key="admin-key-123456789",
        protect_reads=protect_reads,
    )
    client = TestClient(app)
    client.post("/api/login", data={"key": "user-key-123456789"})
    assert "レイアウトを編集" in client.get("/").text
    client.cookies.clear()

    login = client.get("/?edit=1")  # ログインの画面へ送られる
    assert login.url.path == "/login"
    assert "管理者用のキー" in login.text and 'value="/?edit=1"' in login.text
    page = client.post(
        "/api/login", data={"key": "admin-key-123456789", "next": "/?edit=1"}
    )
    assert str(page.url) == "http://testserver/?edit=1"
    assert "edit-data" in page.text


def test_audit_actor_of_an_admin_login_is_the_ui():
    app = _app(admin_key="admin-key-123456789", audit_enabled=True)
    client = TestClient(app)
    client.post("/api/login", data={"key": "admin-key-123456789"})
    body = _load(client)
    body["settings"]["app_title"] = "管理者"
    assert _save(client, body, body["settings"]).status_code == 200
    entry = client.get("/api/audit", params={"table": "_settings"}).json()["entries"][0]
    assert entry["actor"].startswith("ui@")


def test_admin_session_cookie_cannot_be_replayed_after_logout():
    client = TestClient(_app(admin_key="admin-key-123456789"))
    client.post("/api/login", data={"key": "admin-key-123456789"})
    cookie = client.cookies["monitor_admin_session"]
    client.post("/api/logout")
    client.cookies.set("monitor_admin_session", cookie)
    assert client.get("/api/settings").status_code == 401


@pytest.mark.parametrize(
    "target",
    [
        "//evil.example/x",
        "https://evil.example",
        "/a/../b",
        "/\\evil",
        "x",
        "/?edit=2",
        "/?edit=1&next=//evil.example",
        "/table/%2E%2E/x",
        "/%2F%2Fevil.example",
        "/%5C%5Cevil",
        "/x%0D%0ASet-Cookie:a",
    ],
)
def test_login_next_only_returns_inside_the_app(target):
    client = TestClient(_app(api_key="user-key-123456789"))
    res = client.post(
        "/api/login",
        data={"key": "user-key-123456789", "next": target},
        follow_redirects=False,
    )
    assert res.headers["location"] == "/"


@pytest.mark.parametrize(
    "query", ["edit=1", "view=//evil.example", "view=a&next=b", "next=/upload"]
)
def test_login_next_drops_a_query_it_does_not_know(query):
    client = TestClient(_app(api_key="user-key-123456789"))
    res = client.post(
        "/api/login",
        data={"key": "user-key-123456789", "next": f"/settings?{query}"},
        follow_redirects=False,
    )
    assert res.headers["location"] == "/settings"


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
    ],
)
def test_cross_site_requests_are_refused_for_cookie_or_keyless_access(headers):
    client = TestClient(_app())
    body = _load(client)
    res = _save(client, body, body["settings"], **headers)
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "CROSS_SITE_REQUEST"
    res = _patch(client, {"app_title": "x"}, body["revision"], **headers)
    assert res.status_code == 403
    upload = client.post(
        "/api/upload/readings",
        files={"file": ("r.csv", b"id,line,temp\n1,A,1\n")},
        headers=headers,
    )
    assert upload.status_code == 403


def test_same_origin_and_header_key_requests_pass_the_csrf_check():
    client = TestClient(_app(api_key="user-key-123456789"))
    key = {"X-API-Key": "user-key-123456789"}
    body = _load(client, **key)
    res = _save(
        client, body, body["settings"], **key, **{"Sec-Fetch-Site": "cross-site"}
    )
    assert res.status_code == 200  # 鍵をヘッダで送る要求はほかのサイトから作れない
    client.post("/api/login", data={"key": "user-key-123456789"})
    body = _load(client)
    res = _save(
        client,
        body,
        body["settings"],
        **{"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},
    )
    assert res.status_code == 200


def test_settings_page_opens_from_a_link_on_another_site():
    client = TestClient(_app())
    res = client.get("/settings", headers={"Sec-Fetch-Site": "cross-site"})
    assert res.status_code == 200 and "settings-app" in res.text


def test_weak_admin_key_is_warned(caplog):
    _app(admin_key="short")
    assert "MONITOR_ADMIN_KEY が短すぎます" in caplog.text


def test_restored_readonly_after_a_failed_kpi(monkeypatch):
    app = _app(
        _config(
            kpis={
                "bad": KpiCard(title="B", query="SELECT * FROM nope"),
                "good": KpiCard(title="G", query="SELECT 1"),
            }
        )
    )
    db = app.state.db
    calls = []
    original = db.rollback_readonly
    monkeypatch.setattr(
        db, "rollback_readonly", lambda conn: calls.append(conn) or original(conn)
    )
    kpis = {k["key"]: k for k in TestClient(app).get("/api/kpis").json()["kpis"]}
    assert kpis["good"]["value"] == 1.0
    assert len(calls) == 1


def test_rollback_readonly_reapplies_per_transaction_read_only(monkeypatch):
    from monitor_app.db import engine as engine_module

    executed = []
    db = engine_module.Database("sqlite://")
    monkeypatch.setitem(
        engine_module._READONLY_SQL, "sqlite", ("SELECT 'readonly'", None)
    )
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        monkeypatch.setattr(conn, "execute", lambda stmt: executed.append(str(stmt)))
        db.rollback_readonly(conn)
    assert executed == ["SELECT 'readonly'"]
