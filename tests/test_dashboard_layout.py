"""ダッシュボードの並び(dashboard.cards / dashboard.kpis)のテスト。

何も書かなければ今までの画面と同じ(グラフのある全ビューと、すべての KPI)。書いたものは
書いた順に先頭へ並び、config.py に後から増えたものは後ろに続き、消えたものは読み飛ばす。
"""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from monitor_app import (
    AlertRule,
    ChartDef,
    DashboardCard,
    DashboardConfig,
    DashboardKpi,
    KpiCard,
    MonitorConfig,
    ViewDef,
)
from monitor_app.checks import run_checks
from monitor_app.main import create_app
from monitor_app.settings.layout import LayoutCard, dashboard_layout, full_layout
from monitor_app.settings.runtime import AppSettings


def _config(views: dict[str, bool], kpis: str = "", **values) -> MonitorConfig:
    """``views`` はビューの名前 → グラフがあるか。``kpis`` は空白区切りの名前。"""
    return MonitorConfig(
        views={
            name: ViewDef(
                query="SELECT 1 AS n",
                title=f"{name} の表示",
                chart=ChartDef(x="n", y="n") if chart else None,
            )
            for name, chart in views.items()
        },
        kpis={name: KpiCard(title=name, query="SELECT 1") for name in kpis.split()},
        **values,
    )


def _card(view: str, *, table=False, width="normal", default=True) -> LayoutCard:
    return LayoutCard(view, table=table, width=width, default=default)


#: a・b はグラフがあり、log には無い。
VIEWS = {"a": True, "b": True, "log": False}
LOG = _card("log", table=True, default=False)
ALL_HIDDEN = [
    DashboardCard(view="a", hidden=True),
    DashboardCard(view="b", hidden=True),
]


layouts = pytest.mark.parametrize(
    ("views", "dashboard", "cards", "spare"),
    [
        pytest.param(VIEWS, {}, [_card("a"), _card("b")], [LOG], id="何も書かない"),
        pytest.param(
            VIEWS,
            {"views": ["b"]},
            [_card("b")],
            [_card("a", default=False), LOG],
            id="views で選ぶ",
        ),
        pytest.param(
            VIEWS,
            {
                "cards": [
                    DashboardCard(view="b", width="wide"),
                    DashboardCard(view="log", width="full"),
                    DashboardCard(view="a", as_table=True),
                ]
            },
            [
                _card("b", width="wide"),
                _card("log", table=True, width="full", default=False),
                _card("a", table=True),
            ],
            [],
            id="並べ替え・幅・表",
        ),
        pytest.param(
            VIEWS,
            {"views": ["b", "a"], "cards": [DashboardCard(view="log")]},
            [LOG, _card("b"), _card("a")],
            [],
            id="書かなかったカードは views の順で後ろに続く",
        ),
        pytest.param(
            VIEWS,
            {"cards": ALL_HIDDEN},
            [],
            [_card("a"), _card("b"), LOG],
            id="全部隠す",
        ),
        pytest.param(
            {**VIEWS, "new": True},
            {"cards": ALL_HIDDEN},
            [_card("new")],
            [_card("a"), _card("b"), LOG],
            id="全部隠した後に、グラフのあるビューが増えた",
        ),
        pytest.param(
            {**VIEWS, "memo": False},
            {"cards": [DashboardCard(view="b")]},
            [_card("b"), _card("a")],
            [LOG, _card("memo", table=True, default=False)],
            id="グラフの無いビューが増えた",
        ),
        pytest.param(
            VIEWS,
            {"cards": [DashboardCard(view="gone"), DashboardCard(view="b")]},
            [_card("b"), _card("a")],
            [LOG],
            id="書いてあるビューが無くなった",
        ),
        pytest.param(
            {**VIEWS, "a": False},
            {"cards": [DashboardCard(view="a", width="wide")]},
            [_card("a", table=True, width="wide", default=False), _card("b")],
            [LOG],
            id="カードのビューからグラフが無くなった",
        ),
        pytest.param(
            VIEWS,
            {
                "cards": [
                    DashboardCard(view="b", hidden=True),
                    DashboardCard(view="b", width="wide"),
                ]
            },
            [_card("a")],
            [_card("b"), LOG],
            id="2 回書いたら先の方",
        ),
    ],
)


@layouts
def test_cards_and_spare_cards(views, dashboard, cards, spare):
    config = _config(views, dashboard=DashboardConfig(**dashboard))
    layout = dashboard_layout(config)
    assert layout.cards == cards
    assert layout.spare_cards == spare


@layouts
def test_full_layout_names_every_view_and_shows_the_same(
    views, dashboard, cards, spare
):
    config = _config(views, dashboard=DashboardConfig(**dashboard))
    config.dashboard = full_layout(config)
    assert [card.view for card in config.dashboard.cards] == [
        card.view for card in [*cards, *spare]
    ]
    layout = dashboard_layout(config)
    assert layout.cards == cards
    assert layout.spare_cards == spare


kpi_layouts = pytest.mark.parametrize(
    ("names", "entries", "shown", "hidden"),
    [
        pytest.param("x y z", [], ["x", "y", "z"], [], id="何も書かない"),
        pytest.param(
            "x y z",
            [DashboardKpi(kpi="z"), DashboardKpi(kpi="x", hidden=True)],
            ["z", "y"],
            ["x"],
            id="並べ替えて隠す",
        ),
        pytest.param(
            "x new",
            [DashboardKpi(kpi="gone"), DashboardKpi(kpi="x", hidden=True)],
            ["new"],
            ["x"],
            id="増えた KPI と無くなった KPI",
        ),
        pytest.param(
            "x y",
            [DashboardKpi(kpi="y"), DashboardKpi(kpi="y", hidden=True)],
            ["y", "x"],
            [],
            id="2 回書いたら先の方",
        ),
    ],
)


@kpi_layouts
def test_kpis_and_hidden_kpis(names, entries, shown, hidden):
    config = _config({}, names, dashboard=DashboardConfig(kpis=entries))
    layout = dashboard_layout(config)
    assert layout.kpis == shown
    assert layout.hidden_kpis == hidden


@kpi_layouts
def test_full_layout_names_every_kpi_and_shows_the_same(names, entries, shown, hidden):
    config = _config({}, names, dashboard=DashboardConfig(kpis=entries))
    config.dashboard = full_layout(config)
    assert [entry.kpi for entry in config.dashboard.kpis] == [*shown, *hidden]
    layout = dashboard_layout(config)
    assert layout.kpis == shown
    assert layout.hidden_kpis == hidden


def test_full_layout_does_not_call_a_view_without_a_chart_a_table_by_choice():
    """後でグラフを付けたら、グラフで出る。"""
    config = _config({"a": True, "log": False})
    config.dashboard.cards = [DashboardCard(view="log")]
    config.dashboard = full_layout(config)
    config.views["log"].chart = config.views["a"].chart
    assert [card.table for card in dashboard_layout(config).cards] == [False, False]


# ---------------------------------------------------------------------------
# トップページ
# ---------------------------------------------------------------------------
def _client(config: MonitorConfig) -> TestClient:
    return TestClient(create_app(config, AppSettings(database_url="sqlite://")))


def _page_json(html: str, element_id: str) -> dict:
    found = re.search(rf'<script id="{element_id}"[^>]*>(.*?)</script>', html, re.S)
    return json.loads(found[1])


def _listed(html: str) -> list[str]:
    """カードの下の「そのほかの画面」のリンク(サイドバーのリンクは含めない)。"""
    lists = re.findall(r'<nav class="view-list"[^>]*>(.*?)</nav>', html, re.S)
    return re.findall(r'href="[^"]*/table/([^"]+)"', "".join(lists))


def test_page_without_a_layout_shows_what_it_did_before():
    config = _config(VIEWS, "x y", dashboard=DashboardConfig(columns=2))
    html = _client(config).get("/").text
    chart = config.views["a"].chart.model_dump()
    assert _page_json(html, "dashboard-config") == {
        "columns": 2,
        "views": [
            {
                "name": name,
                "title": f"{name} の表示",
                "chart": chart,
                "table": False,
                "width": "normal",
            }
            for name in ("a", "b")
        ],
        "kpis": ["x", "y"],
        "alert_display": config.alert_display.model_dump(),
    }
    assert _listed(html) == ["log"]


def test_page_follows_the_layout_and_keeps_hidden_views_reachable():
    config = _config(
        VIEWS,
        "x y",
        dashboard=DashboardConfig(
            cards=[
                DashboardCard(view="log", width="full"),
                DashboardCard(view="a", hidden=True),
            ],
            kpis=[DashboardKpi(kpi="y"), DashboardKpi(kpi="x", hidden=True)],
        ),
    )
    html = _client(config).get("/").text
    page = _page_json(html, "dashboard-config")
    assert [(v["name"], v["table"], v["width"]) for v in page["views"]] == [
        ("log", True, "full"),
        ("b", False, "normal"),
    ]
    assert page["views"][0]["chart"] is None
    assert page["kpis"] == ["y"]
    assert _listed(html) == ["a"]


@pytest.mark.parametrize(
    ("views", "kpis", "dashboard", "says_so"),
    [
        pytest.param(VIEWS, "x", {}, False, id="何も隠していない"),
        pytest.param({"log": False}, "", {}, False, id="出すものが初めから無い"),
        pytest.param(VIEWS, "x", {"cards": ALL_HIDDEN}, False, id="数字は出ている"),
        pytest.param(VIEWS, "", {"cards": ALL_HIDDEN}, True, id="グラフを全部隠した"),
        pytest.param(
            {}, "x", {"kpis": [DashboardKpi(kpi="x", hidden=True)]}, True, id="数字だけ"
        ),
    ],
)
def test_page_says_so_when_everything_is_hidden(views, kpis, dashboard, says_so):
    config = _config(views, kpis, dashboard=DashboardConfig(**dashboard))
    html = _client(config).get("/").text
    assert ("すべて隠してあります" in html) is says_so


def test_page_has_no_kpi_area_when_every_kpi_is_hidden():
    config = _config(VIEWS, "x")
    assert 'id="kpi-grid"' in _client(config).get("/").text
    config.dashboard.kpis = [DashboardKpi(kpi="x", hidden=True)]
    assert 'id="kpi-grid"' not in _client(config).get("/").text


def test_wall_display_and_api_ignore_the_layout():
    config = _config(
        VIEWS,
        "x",
        alerts=[AlertRule(view="a", column="n", op=">", value=0)],
        dashboard=DashboardConfig(
            cards=ALL_HIDDEN, kpis=[DashboardKpi(kpi="x", hidden=True)]
        ),
    )
    client = _client(config)
    wall = client.get("/kiosk").text
    assert [v["name"] for v in _page_json(wall, "kiosk-config")["views"]] == list(VIEWS)
    assert 'id="kpi-grid"' in wall
    assert [k["key"] for k in client.get("/api/kpis").json()["kpis"]] == ["x"]
    client.get("/api/views/a")
    assert [a["view"] for a in client.get("/api/alerts").json()["alerts"]] == ["a"]


# ---------------------------------------------------------------------------
# 点検
# ---------------------------------------------------------------------------
def test_check_warns_about_unknown_names_with_a_suggestion():
    config = _config(
        {"stock": True},
        "shipped",
        dashboard=DashboardConfig(
            cards=[DashboardCard(view="stok"), DashboardCard(view="stock")],
            kpis=[DashboardKpi(kpi="zzz")],
        ),
    )
    issues = run_checks(config, AppSettings(database_url="sqlite://"))
    found = [i for i in issues if i.code == "dashboard-unknown-name"]
    assert [i.level for i in found] == ["warning", "warning"]
    assert "dashboard.cards のビュー 'stok'" in found[0].message
    assert found[0].hint == "'stock' の誤りではありませんか?"
    assert "dashboard.kpis の KPI 'zzz'" in found[1].message
    assert found[1].hint is None
