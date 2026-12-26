"""base.html / app.css / theme.js の UI 基盤テスト(U02)。

テスト対象:
- / と /table/<view_name> にサイドバー nav 要素とテーマトグルボタンが含まれる
- メニューはダッシュボードから始まり、いま開いている画面だけに印が付く
- ビューリンクが title で表示される
- group 付き config でグループ見出しが出る
- theme.js が /static/js/theme.js で 200 を返す
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from monitor_app import MonitorConfig, ViewDef
from monitor_app.main import create_app
from monitor_app.settings.runtime import AppSettings


def _make_client(config: MonitorConfig) -> TestClient:
    """MonitorConfig からテスト用クライアントを生成するヘルパ。"""
    settings = AppSettings(database_url="sqlite:///:memory:")
    app = create_app(config, settings)
    return TestClient(app)


# ---------------------------------------------------------------------------
# サイドバー nav 要素とテーマトグルボタン(conftest の client フィクスチャ使用)
# ---------------------------------------------------------------------------


def test_index_has_sidebar(client: TestClient) -> None:
    """/ のレスポンスにサイドバー要素(id="sidebar")が含まれる。"""
    res = client.get("/")
    assert res.status_code == 200
    assert 'id="sidebar"' in res.text


def test_index_has_theme_toggle(client: TestClient) -> None:
    """/ のレスポンスにテーマトグルボタン(id="theme-toggle")が含まれる。"""
    res = client.get("/")
    assert res.status_code == 200
    assert 'id="theme-toggle"' in res.text


def test_table_page_has_sidebar(client: TestClient) -> None:
    """/table/users_view にサイドバー要素が含まれる。"""
    res = client.get("/table/users_view")
    assert res.status_code == 200
    assert 'id="sidebar"' in res.text


def test_table_page_has_theme_toggle(client: TestClient) -> None:
    """/table/users_view にテーマトグルボタンが含まれる。"""
    res = client.get("/table/users_view")
    assert res.status_code == 200
    assert 'id="theme-toggle"' in res.text


# ---------------------------------------------------------------------------
# ビューリンクが title で表示される
# ---------------------------------------------------------------------------


def test_sidebar_shows_view_title(client: TestClient) -> None:
    """サイドバーのビューリンクに title(「ユーザー」)が含まれる。"""
    res = client.get("/")
    assert res.status_code == 200
    assert "ユーザー" in res.text


def test_table_page_sidebar_shows_view_title(client: TestClient) -> None:
    """/table/users_view のサイドバーにも「ユーザー」が含まれる。"""
    res = client.get("/table/users_view")
    assert res.status_code == 200
    assert "ユーザー" in res.text


# ---------------------------------------------------------------------------
# メニュー(サイドバーのリンク)
# ---------------------------------------------------------------------------


def _menu(html: str) -> str:
    nav = re.search(r'<nav[^>]*aria-label="メニュー">(.*?)</nav>', html, re.S)
    assert nav, "メニューが無い"
    return nav[1]


def test_menu_starts_with_the_dashboard(client: TestClient) -> None:
    menu = _menu(client.get("/").text)
    links = re.findall(r'<a href="([^"]*)".*?>(.*?)</a>', menu, re.S)
    assert [(href, re.sub("<[^>]*>", "", body).strip()) for href, body in links] == [
        ("/", "ダッシュボード"),
        ("/table/users_view", "ユーザー"),
        ("/table/orders_summary", "注文"),
        ("/kiosk", "大型表示"),
        ("/upload", "CSV の取り込み"),
        ("/settings", "設定"),
    ]
    # 絵は飾りなので、読み上げない
    icons = re.findall(
        r'<svg class="icon" aria-hidden="true"><use href="#i-(\w+)', menu
    )
    assert icons == ["dashboard", "screen", "upload", "settings"]


@pytest.mark.parametrize("page", ["/", "/table/users_view"])
def test_menu_marks_only_the_open_page(client: TestClient, page: str) -> None:
    menu = _menu(client.get(page).text)
    assert re.findall(r'<a href="([^"]*)"[^>]*aria-current="page"', menu) == [page]


# ---------------------------------------------------------------------------
# group 付き config でグループ見出しが出る
# ---------------------------------------------------------------------------


def test_grouped_config_shows_group_labels() -> None:
    """group 付き ViewDef を持つ config でグループ見出しがレンダリングされる。"""
    config = MonitorConfig(
        views={
            "machine_log": ViewDef(
                query="SELECT 1 AS ts, 2 AS val",
                title="機械ログ",
                group="製造ライン",
            ),
            "users_view": ViewDef(
                query="SELECT 1 AS id",
                title="ユーザー",
            ),
        }
    )
    client = _make_client(config)
    res = client.get("/")
    assert res.status_code == 200
    assert "製造ライン" in res.text


def test_grouped_config_shows_ungrouped_as_other() -> None:
    """グループなしビューと named グループが混在するとき「その他」見出しが出る。"""
    config = MonitorConfig(
        views={
            "grouped_view": ViewDef(
                query="SELECT 1 AS ts",
                title="グループ付きビュー",
                group="設備",
            ),
            "plain_view": ViewDef(
                query="SELECT 1 AS x",
                title="グループなしビュー",
            ),
        }
    )
    client = _make_client(config)
    res = client.get("/")
    assert res.status_code == 200
    assert "その他" in res.text


# ---------------------------------------------------------------------------
# theme.js が静的ファイルとして提供される
# ---------------------------------------------------------------------------


def test_theme_js_served(client: TestClient) -> None:
    """GET /static/js/theme.js が 200 を返す。"""
    res = client.get("/static/js/theme.js")
    assert res.status_code == 200
