"""画面のアラートの設定(見せ方・設定ページへの入口)のテスト。

行の描き方は tests/js/alerts-ui.test.mjs、実際の画面は tests/e2e/test_browser_ui.py が確かめる。
"""

from __future__ import annotations

import html
import json
import re

import pytest
from fastapi.testclient import TestClient

from monitor_app import AlertDisplay, MonitorConfig, ViewDef
from monitor_app.main import create_app
from monitor_app.settings.runtime import AppSettings


def _client(config: MonitorConfig, **settings) -> TestClient:
    return TestClient(
        create_app(config, AppSettings(database_url="sqlite://", **settings))
    )


@pytest.mark.parametrize("page", ["/", "/table/v", "/kiosk"])
def test_every_screen_gets_the_alert_display(page):
    display = AlertDisplay(warning="summary", info="off", blink=False)
    config = MonitorConfig(
        views={"v": ViewDef(query="SELECT 1 AS n")}, alert_display=display
    )
    text = html.unescape(_client(config).get(page).text)
    [found] = re.findall(r'\{"critical":[^}]*\}', text)
    assert json.loads(found) == display.model_dump()


#: 名前が URL にそのまま書けないビュー
VIEW, QUOTED = "在庫 一覧", "%E5%9C%A8%E5%BA%AB%20%E4%B8%80%E8%A6%A7"
STOCK = MonitorConfig(views={VIEW: ViewDef(query="SELECT 1 AS n")})
SETTINGS_LINK = f'href="/settings?view={QUOTED}#alerts"'


def test_table_page_links_to_the_alerts_of_its_view():
    assert SETTINGS_LINK in _client(STOCK).get(f"/table/{QUOTED}").text


def test_the_link_leads_through_the_login_to_the_same_view():
    key = "admin-key-123456789"
    client = _client(STOCK, admin_key=key)
    assert SETTINGS_LINK in client.get(f"/table/{QUOTED}").text

    target = f"/settings?view={QUOTED}"
    login = client.get(target)  # ログインの画面へ移る
    assert login.url.path == "/login" and login.url.params["next"] == target
    assert "管理者用のキー" in login.text and f'value="{target}"' in login.text
    wrong = client.post("/api/login", data={"key": "x" * 16, "next": target})
    assert wrong.url.params["next"] == target
    done = client.post("/api/login", data={"key": key, "next": target})
    assert str(done.url).endswith(target) and "settings-app" in done.text


def test_no_link_while_the_settings_page_cannot_be_used():
    page = _client(STOCK, host="0.0.0.0").get(f"/table/{QUOTED}")
    assert page.status_code == 200 and "/settings?view=" not in page.text
