"""ダッシュボード UI のテスト(U03)。

index ページの新ダッシュボード構成を検証する。
- dashboard-config JSON に chart 付きビューだけが入っている
- 見出し・アラート・数字のカード・グラフ・そのほかの画面・データ入力の順に並ぶ
- chart なしビューが list_views セクションにリンクとして出る(title 表示)
- ビュー 0 件 config でも 200 で空状態文言が出る
- /static/js/dashboard.js と /static/css/dashboard.css が 200
"""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from monitor_app import (
    AlertRule,
    DashboardCard,
    FormDef,
    KpiCard,
    MonitorConfig,
    TableDef,
    ViewDef,
)
from monitor_app.main import create_app
from monitor_app.settings.declarative import ChartDef
from monitor_app.settings.runtime import AppSettings


@pytest.fixture
def chart_def() -> ChartDef:
    """テスト用チャート定義。"""
    return ChartDef(x="id", y="amount")


@pytest.fixture
def config_with_chart(chart_def) -> MonitorConfig:
    """chart 付きビュー・chart なしビュー・KPI・入力フォームを持つ config。"""
    return MonitorConfig(
        tables={
            "orders": TableDef(
                columns=["id", "amount"],
                primary_key="id",
                form=FormDef(),
            ),
        },
        kpis={"count": KpiCard(title="注文", query="SELECT COUNT(*) FROM orders")},
        views={
            "chart_view": ViewDef(
                query="SELECT id, amount FROM orders",
                title="注文グラフ",
                chart=chart_def,
            ),
            "plain_view": ViewDef(
                query="SELECT id, amount FROM orders",
                title="注文一覧",
            ),
        },
    )


@pytest.fixture
def config_no_views() -> MonitorConfig:
    """ビューが 1 つもない config。"""
    return MonitorConfig()


@pytest.fixture
def client_with_chart(config_with_chart) -> TestClient:
    settings = AppSettings(database_url="sqlite:///:memory:")
    app = create_app(config_with_chart, settings)
    return TestClient(app)


@pytest.fixture
def client_no_views(config_no_views) -> TestClient:
    settings = AppSettings(database_url="sqlite:///:memory:")
    app = create_app(config_no_views, settings)
    return TestClient(app)


# ---- テスト本体 ----------------------------------------------------------


def test_dashboard_config_contains_chart_views_only(client_with_chart):
    """dashboard-config JSON には chart 付きビューだけが入る。"""
    res = client_with_chart.get("/")
    assert res.status_code == 200
    assert "dashboard-config" in res.text

    # JSON を抽出して検証
    # <script id="dashboard-config" type="application/json">…</script>
    m = re.search(
        r'<script[^>]*id="dashboard-config"[^>]*>(.*?)</script>',
        res.text,
        re.DOTALL,
    )
    assert m, "dashboard-config script が見つからない"
    cfg = json.loads(m.group(1))

    view_names = [v["name"] for v in cfg["views"]]
    assert "chart_view" in view_names, "chart 付きビューが含まれていない"
    assert "plain_view" not in view_names, "chart なしビューが含まれている"


def test_dashboard_sections_are_in_reading_order(client_with_chart):
    main = client_with_chart.get("/").text.split("<main")[1]
    order = [
        "<h1>ダッシュボード</h1>",
        'id="status-bar"',
        'id="alert-banner"',
        'id="kpi-grid"',
        'id="dashboard-grid"',
        "<h2>そのほかの画面</h2>",
        "<h2>データ入力</h2>",
    ]
    assert sorted(order, key=main.index) == order


def test_dashboard_links_to_the_wall_display_without_a_kiosk_setting(
    config_with_chart, client_with_chart
):
    """/kiosk は設定が無くても開けるので、リンクもいつも出す。"""
    assert config_with_chart.kiosk is None
    main = client_with_chart.get("/").text.split("<main")[1]
    link = re.search(r'<a[^>]*href="/kiosk">(.*?)</a>', main, re.S)
    assert link and link[1].endswith("大型表示")


@pytest.mark.parametrize(
    ("cards", "loaded"),
    [
        pytest.param([], ["chart.umd.min.js", "chart-view.js"], id="グラフだけ"),
        pytest.param(
            [DashboardCard(view="plain_view")],
            ["chart.umd.min.js", "chart-view.js", "table-render.js"],
            id="グラフと表",
        ),
        pytest.param(
            [DashboardCard(view="chart_view", as_table=True)],
            ["table-render.js"],
            id="グラフも表で出す",
        ),
        pytest.param([DashboardCard(view="chart_view", hidden=True)], [], id="無し"),
    ],
)
def test_page_loads_only_the_scripts_its_cards_need(config_with_chart, cards, loaded):
    config_with_chart.dashboard.cards = cards
    settings = AppSettings(database_url="sqlite:///:memory:")
    html = TestClient(create_app(config_with_chart, settings)).get("/").text
    scripts = re.findall(r'<script src="/static/js/([\w.-]+)', html)
    optional = ("chart.umd.min.js", "chart-view.js", "table-render.js")
    assert [name for name in scripts if name in optional] == loaded
    assert scripts[-1] == "dashboard.js"  # 使う部品がそろってから動く


@pytest.mark.parametrize("enabled", [True, False])
def test_no_alerts_line_needs_a_working_alert_rule(
    config_with_chart, client_with_chart, enabled
):
    """何も監視していないのに「アラートはありません」と言わない。"""
    assert "アラートはありません" not in client_with_chart.get("/").text
    config_with_chart.alerts = [
        AlertRule(view="chart_view", column="amount", op=">", value=1, enabled=enabled)
    ]
    settings = AppSettings(database_url="sqlite:///:memory:")
    page = TestClient(create_app(config_with_chart, settings)).get("/").text
    assert ("アラートはありません" in page) is enabled


def test_chart_less_views_appear_in_list(client_with_chart):
    """chart なしビューが「そのほかの画面」にタイトル付きリンクとして出る。"""
    res = client_with_chart.get("/")
    assert res.status_code == 200
    # plain_view の title「注文一覧」がリンクテキストとして存在する
    assert "注文一覧" in res.text
    # chart_view はリンク一覧に出ない(dashboard-grid に入る)
    # ただし dashboard-grid カードのタイトルリンクとしては存在する
    # → plain_view の /table/plain_view リンクが存在すること
    assert "/table/plain_view" in res.text


def test_empty_views_returns_200_with_guidance(client_no_views):
    """ビュー 0 件 config でも 200 で空状態の config 誘導文言が出る。"""
    res = client_no_views.get("/")
    assert res.status_code == 200
    assert "config.py" in res.text


def test_dashboard_js_accessible(client_with_chart):
    """/static/js/dashboard.js が 200 で返る。"""
    res = client_with_chart.get("/static/js/dashboard.js")
    assert res.status_code == 200


def test_dashboard_css_accessible(client_with_chart):
    """/static/css/dashboard.css が 200 で返る。"""
    res = client_with_chart.get("/static/css/dashboard.css")
    assert res.status_code == 200
