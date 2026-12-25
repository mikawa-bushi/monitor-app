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
