"""同梱 UI のブラウザ E2E(任意): 実サーバ + ヘッドレス Chrome を DevTools プロトコルで操作する。

既定ではスキップする。``MONITOR_TEST_CHROME`` に Chrome / Chromium /
chrome-headless-shell の実行ファイルを指定すると走る。追加の起動引数は
``MONITOR_TEST_CHROME_ARGS``(例: ユーザー名前空間を作れない Ubuntu 24.04 以降では
``--no-sandbox``)::

    MONITOR_TEST_CHROME=/path/to/chrome uv run python -m pytest tests/e2e/test_browser_ui.py

サーバはサブパス配信(``MONITOR_ROOT_PATH=/monitor``)で起動し、プレフィックスを外さない
プロキシと同じ ``/monitor/...`` でアクセスする。JS の URL 組み立て(MonitorCore.url)も
同時に確かめるため。ルート配信の HTML は tests/test_web_serving.py が確かめている。
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from contract import helpers

pytestmark = pytest.mark.e2e

CHROME = os.environ.get("MONITOR_TEST_CHROME")
#: E2E のサーバーの管理者の鍵(MONITOR_ADMIN_KEY)。
ADMIN_KEY = "e2e-admin-key-0123456789"
ADMIN = {"X-API-Key": ADMIN_KEY}
CONTRAST_JS = (Path(__file__).parent / "browser_contrast.js").read_text(
    encoding="utf-8"
)
ROOT = "/monitor"
#: 表のページの右上の、自動更新の状態
STATUS = 'document.getElementById("status").innerText'

if not CHROME:
    pytest.skip(
        "MONITOR_TEST_CHROME(Chrome の実行ファイル)が未設定", allow_module_level=True
    )


# ---------------------------------------------------------------------------
# 最小限の DevTools プロトコル クライアント
# ---------------------------------------------------------------------------
class WebSocket:
    """DevTools と話す WebSocket(RFC 6455)のクライアント。標準ライブラリだけで動かす。

    Chrome はメッセージを分割せずに 1 フレームで送るので、続きのフレームは扱わない。
    受け取ったバイト列は buffer に貯め、1 フレームがそろってから取り出す(recv が
    フレームの途中で時間切れになっても、届いた分を失わない)。
    """

    def __init__(self, sock: socket.socket, path: str) -> None:
        self.sock = sock
        self.buffer = bytearray()
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
        )
        deadline = time.monotonic() + 15
        while b"\r\n\r\n" not in self.buffer:
            self._fill(len(self.buffer) + 1, deadline)
        head, _, rest = bytes(self.buffer).partition(b"\r\n\r\n")
        if not head.startswith(b"HTTP/1.1 101"):
            raise ConnectionError(
                f"DevTools に接続できません: {head.splitlines()[0]!r}"
            )
        self.buffer = bytearray(rest)

    def _fill(self, size: int, deadline: float) -> None:
        """buffer が size バイトになるまで受け取る(deadline を過ぎたら TimeoutError)。"""
        while len(self.buffer) < size:
            self.sock.settimeout(max(deadline - time.monotonic(), 0.001))
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("Chrome が DevTools の接続を閉じました")
            self.buffer += chunk

    def _send_frame(self, opcode: int, data: bytes) -> None:
        size = len(data)
        if size < 126:
            head = bytes([0x80 | opcode, 0x80 | size])
        elif size < 65536:
            head = bytes([0x80 | opcode, 0x80 | 126]) + size.to_bytes(2, "big")
        else:
            head = bytes([0x80 | opcode, 0x80 | 127]) + size.to_bytes(8, "big")
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(head + mask + masked)

    def send(self, text: str) -> None:
        self._send_frame(0x1, text.encode())

    def recv(self, timeout: float) -> str:
        """次のテキストのメッセージ。timeout 秒で届かなければ TimeoutError。"""
        deadline = time.monotonic() + timeout
        while True:
            self._fill(2, deadline)
            start, size = 2, self.buffer[1] & 0x7F
            if size == 126:
                self._fill(4, deadline)
                start, size = 4, int.from_bytes(self.buffer[2:4], "big")
            elif size == 127:
                self._fill(10, deadline)
                start, size = 10, int.from_bytes(self.buffer[2:10], "big")
            self._fill(start + size, deadline)
            opcode = self.buffer[0] & 0x0F
            payload = bytes(self.buffer[start : start + size])
            del self.buffer[: start + size]
            if opcode == 0x1:
                return payload.decode()
            if opcode == 0x8:
                raise ConnectionError("Chrome が DevTools の接続を閉じました")
            if opcode == 0x9:
                self._send_frame(0xA, payload)


class Cdp:
    def __init__(self, ws) -> None:
        self.ws = ws
        self._id = 0
        self.events: list[dict] = []

    def send(self, method: str, params: dict | None = None, session=None) -> dict:
        self._id += 1
        message = {"id": self._id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        self.ws.send(json.dumps(message))
        deadline = time.monotonic() + 30
        while True:
            data = json.loads(
                self.ws.recv(timeout=max(0.1, deadline - time.monotonic()))
            )
            if data.get("id") == self._id:
                if "error" in data:
                    raise RuntimeError(f"{method}: {data['error']}")
                return data.get("result", {})
            self.events.append(data)

    def pump(self, seconds: float) -> None:
        """イベントを受け取りながら待つ。"""
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            try:
                self.events.append(json.loads(self.ws.recv(timeout=left)))
            except TimeoutError:
                break


class Tab:
    def __init__(self, cdp: Cdp, context: str) -> None:
        self.cdp = cdp
        self.target = cdp.send(
            "Target.createTarget", {"url": "about:blank", "browserContextId": context}
        )["targetId"]
        self.session = cdp.send(
            "Target.attachToTarget", {"targetId": self.target, "flatten": True}
        )["sessionId"]
        for domain in ("Page", "Runtime", "Network"):
            self.send(f"{domain}.enable")

    def send(self, method: str, params: dict | None = None) -> dict:
        return self.cdp.send(method, params, self.session)

    def eval(self, expression: str):
        result = self.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in result:
            raise AssertionError(f"JS の評価に失敗: {result['exceptionDetails']}")
        return result["result"].get("value")

    def goto(self, url: str) -> None:
        self.send("Page.navigate", {"url": url})
        self.wait_for("document.readyState === 'complete'")

    def wait_for(self, expression: str, timeout: float = 8.0):
        deadline = time.monotonic() + timeout
        while True:
            try:
                value = self.eval(expression)
            except RuntimeError as exc:
                # 次のページへ移る途中に重なると、評価は値を返さずに失敗する
                if "navigated" not in str(exc):
                    raise
                value = None
            if value:
                return value
            if time.monotonic() > deadline:
                raise AssertionError(
                    f"{timeout} 秒待っても成り立ちません: {expression}"
                )
            self.cdp.pump(0.1)

    def network(self, method: str) -> list[dict]:
        return [
            e["params"]
            for e in self.cdp.events
            if e.get("sessionId") == self.session and e.get("method") == method
        ]

    def errors(self) -> list[str]:
        return [
            json.dumps(e["params"])[:300]
            for e in self.cdp.events
            if e.get("sessionId") == self.session
            and (
                e.get("method") == "Runtime.exceptionThrown"
                or (
                    e.get("method") == "Runtime.consoleAPICalled"
                    and e["params"]["type"] == "error"
                )
            )
        ]

    def set_hidden(self, hidden: bool) -> None:
        """タブの表示状態の変化を再現する(ヘッドレスでは全タブが visible のため)。"""
        state = "hidden" if hidden else "visible"
        self.eval(f"""(() => {{
              Object.defineProperty(document, "hidden",
                {{ configurable: true, get: () => {str(hidden).lower()} }});
              Object.defineProperty(document, "visibilityState",
                {{ configurable: true, get: () => "{state}" }});
              document.dispatchEvent(new Event("visibilitychange")); return 1; }})()""")

    def close(self) -> None:
        self.cdp.send("Target.closeTarget", {"targetId": self.target})


# ---------------------------------------------------------------------------
# フィクスチャ
# ---------------------------------------------------------------------------
def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _request(
    port: int, method: str, path: str, body=None, headers: dict | None = None
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        payload = json.dumps(body).encode() if body is not None else None
        headers = dict(headers or {})
        if payload:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        res = conn.getresponse()
        return res.status, res.read()
    finally:
        conn.close()


@contextlib.contextmanager
def _running(
    project: Path, env: dict[str, str], *args: str, port: int | None = None
) -> Iterator[int]:
    """project のサーバーを動かし、ポートを渡す。"""
    port = port or _free_port()
    command = [sys.executable, "-m", "monitor_app", "runserver", "--port", str(port)]
    log_path = project / "server.log"
    with log_path.open("wb") as log:
        proc = subprocess.Popen(
            [*command, *args],
            cwd=project,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                try:
                    if _request(port, "GET", ROOT + "/api/health")[0] == 200:
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                pytest.fail(log_path.read_text(encoding="utf-8", errors="replace"))
            yield port
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("browser-ui")
    env = helpers.child_env()
    env["MONITOR_ROOT_PATH"] = ROOT
    # 管理の機能(設定・CSV の取り込み)だけに鍵をかける(閲覧と書き込みは鍵なしのまま)
    env["MONITOR_ADMIN_KEY"] = ADMIN_KEY
    created = helpers.run_cli("startproject", "proj", cwd=tmp, env=env)
    assert created.returncode == 0, created.stderr.decode("utf-8", "replace")
    project = tmp / "proj"
    config = project / "config.py"
    text = config.read_text(encoding="utf-8")
    # critical のアラートが出ている間はキオスクがそのビューに留まるため warning にする
    text = text.replace('level="critical",', 'level="warning",')
    text = text.replace("KioskConfig(rotate_seconds=15", "KioskConfig(rotate_seconds=2")
    # 主キーを自動で採番しない(文字列の主キーの)表とそのフォーム
    text = text.replace(
        "        # 時系列データ(センサ・PLC の計測値)の例。",
        '        "locations": TableDef(columns={"code": "str", "zone": "str", "cold": "bool"},'
        ' primary_key="code", form=FormDef(labels={"code": "棚番"})),\n'
        "        # 時系列データ(センサ・PLC の計測値)の例。",
    )
    config.write_text(text, encoding="utf-8")
    with _running(project, env, "--import-csv") as port:
        yield port


@pytest.fixture(scope="module")
def browser(tmp_path_factory):
    profile = tmp_path_factory.mktemp("chrome-profile")
    args = [
        CHROME,
        "--headless",
        "--remote-debugging-port=0",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        *shlex.split(os.environ.get("MONITOR_TEST_CHROME_ARGS", "")),
        "about:blank",
    ]
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        port_file = profile / "DevToolsActivePort"
        deadline = time.monotonic() + 20
        while not port_file.exists() or len(port_file.read_text().split()) < 2:
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail("Chrome が起動しません(MONITOR_TEST_CHROME_ARGS を確認)")
            time.sleep(0.1)
        port, path = port_file.read_text().split()[:2]
        with socket.create_connection(("127.0.0.1", int(port)), timeout=15) as sock:
            yield Cdp(WebSocket(sock, path))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)


@contextlib.contextmanager
def _new_tab(browser: Cdp) -> Iterator[Tab]:
    context = browser.send("Target.createBrowserContext")["browserContextId"]
    page = Tab(browser, context)
    yield page
    page.close()
    browser.send("Target.disposeBrowserContext", {"browserContextId": context})


@pytest.fixture
def tab(browser):
    with _new_tab(browser) as page:
        yield page


@pytest.fixture
def other_tab(browser):
    """別の人の画面(ログインも別)。"""
    with _new_tab(browser) as page:
        yield page


def _url(port: int, path: str) -> str:
    return f"http://127.0.0.1:{port}{ROOT}{path}"


def _rows(tab: Tab) -> int:
    return tab.eval('document.querySelectorAll("#tbody tr").length')


#: _icons.html に無い絵を指している <use>(名前を間違えると、何も出ずエラーにもならない)
MISSING_ICONS_JS = """[...document.querySelectorAll("use")]
    .map((use) => use.getAttribute("href")).filter((id) => !document.querySelector(id))"""


# ---------------------------------------------------------------------------
# テスト
# ---------------------------------------------------------------------------
PAGES = [
    "/",
    "/table/products_view",
    "/table/orders_summary",
    "/form/orders",
    "/kiosk",
    "/login",
]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("page", PAGES)
def test_text_is_readable_in_both_themes(server, tab, page, theme):
    tab.goto(_url(server, page))
    if page == "/kiosk":  # キオスクのテーマは config で決まる(両方を確かめる)
        tab.eval(f'document.documentElement.setAttribute("data-theme", "{theme}")')
    else:
        tab.eval(f'localStorage.setItem("monitor-theme", "{theme}")')
        tab.goto(_url(server, page))
    tab.cdp.pump(1.5)  # データの描画を待つ
    tab.eval('document.querySelectorAll("details").forEach(d => d.open = true); 1')
    tab.cdp.pump(0.3)
    result = tab.eval(CONTRAST_JS)
    assert result["theme"] == theme
    assert result["checked"] > 0
    assert result["failing"] == [], result["failing"]
    assert tab.errors() == []


def test_theme_button_says_what_pressing_it_does(server, tab):
    state = """(() => { const button = document.getElementById("theme-toggle");
        return [document.documentElement.dataset.theme, button.title,
                button.getAttribute("aria-label")]; })()"""
    to_dark, to_light = "画面を暗い色にする", "画面を明るい色にする"
    tab.goto(_url(server, "/"))
    tab.eval('localStorage.setItem("monitor-theme", "light"); 1')
    tab.goto(_url(server, "/"))
    assert tab.eval(state) == ["light", to_dark, to_dark]
    tab.eval('document.getElementById("theme-toggle").click(); 1')
    assert tab.eval(state) == ["dark", to_light, to_light]
    tab.goto(_url(server, "/table/users_view"))  # 次の画面でも、いまの色に合った名前
    assert tab.eval(state) == ["dark", to_light, to_light]


# 真ん中から上下左右に 17px ずれると、押せなくなるもの(文の中のリンクは除く)
SMALL_TARGETS_JS = """((root) => [...document.querySelectorAll(
        ["a", "button", "summary", "input", "select", "textarea"].map((tag) => root + tag))]
    .filter((el) => el.checkVisibility() && !el.disabled && !el.closest("p, [inert]"))
    .flatMap((el) => {
        const area = el.closest("label") || el;
        area.scrollIntoView({ block: "center", behavior: "instant" });
        const box = area.getBoundingClientRect();
        const pressed = ([dx, dy]) => area.contains(document.elementFromPoint(
            box.left + box.width / 2 + dx, box.top + box.height / 2 + dy));
        return [[0, -17], [0, 17], [-17, 0], [17, 0]].every(pressed) ? [] : [
            [area.innerText || el.id, Math.round(box.width), Math.round(box.height)]];
    }))(%s)"""


@pytest.mark.parametrize("width", [360, 1440])
def test_everything_is_big_enough_for_a_finger(server, charts, tab, width):
    """押せるところは、どれも縦横 34px 以上ある。"""
    _screen(tab, width, 900, mobile=width < 600)

    def small(root: str = "") -> list:
        return tab.eval(SMALL_TARGETS_JS % json.dumps(root))

    for port, page, drawn in (
        (server, "/", "!!document.querySelector('.alert-item')"),
        (server, "/form/orders", "true"),
        (server, "/form/locations", "true"),
        (server, "/kiosk", "document.querySelectorAll('.view-pill').length > 1"),
        (charts, "/", "document.querySelectorAll('button.chart-key').length > 5"),
        (charts, "/table/usage", "!!document.querySelector('button.chart-key')"),
    ):
        tab.goto(_url(port, page))
        tab.wait_for(drawn)
        assert small() == [], page
    if width < 600:
        tab.goto(_url(server, "/"))
        tab.eval('document.getElementById("hamburger").click(); 1')
        tab.wait_for(
            "document.getElementById('sidebar').getBoundingClientRect().left === 0"
        )
        assert small("#sidebar ") == []

    _login_as_admin(tab, server, "/settings")
    _settings_loaded(tab)
    for name in tab.eval(
        "[...document.querySelectorAll('[data-tab]')].map((el) => el.dataset.tab)"
    ):
        tab.eval(
            f"document.querySelector('[data-tab={name}]').click();"
            f"document.querySelectorAll('[data-panel={name}] :is(summary, .rule__head)')"
            ".forEach((el) => el.click()); 1"
        )
        assert small() == [], name
    for page in ("/upload", "/?edit=1"):
        tab.goto(_url(server, page))
        assert small() == [], page


def test_assets_and_api_calls_stay_under_the_root_path(server, tab):
    for page in ("/", "/table/products_view", "/kiosk", "/form/orders"):
        tab.goto(_url(server, page))
        tab.cdp.pump(1.0)
    urls = [r["request"]["url"] for r in tab.network("Network.requestWillBeSent")]
    statuses = {
        r["response"]["url"]: r["response"]["status"]
        for r in tab.network("Network.responseReceived")
    }
    assert urls
    outside = [u for u in urls if not u.startswith(_url(server, "/"))]
    assert outside == []
    assert [u for u, s in statuses.items() if s >= 400] == []
    assets = [u for u in urls if "/static/" in u]
    assert assets and all("?v=" in u for u in assets)


def test_table_page_streams_updates_over_sse(server, tab):
    tab.goto(_url(server, "/table/orders_summary"))
    tab.wait_for('document.querySelectorAll("#tbody tr").length > 0')
    before = _rows(tab)
    status, _ = _request(
        server,
        "POST",
        ROOT + "/api/tables/orders",
        {"user_id": 1, "product_id": 2, "amount": 3},
    )
    assert status == 201
    tab.wait_for(f'document.querySelectorAll("#tbody tr").length === {before + 1}')
    streams = [
        r
        for r in tab.network("Network.requestWillBeSent")
        if r.get("type") == "EventSource"
    ]
    assert [r["request"]["url"] for r in streams] == [
        _url(server, "/api/views/orders_summary/stream")
    ]
    banner = tab.eval(
        'document.getElementById("alert-banner").getAttribute("aria-live")'
    )
    assert banner == "polite"  # warning は polite(critical なら role=alert)
    assert tab.eval(STATUS) == "自動更新中"


def test_hidden_tab_closes_the_stream_and_refreshes_when_visible(server, tab):
    tab.goto(_url(server, "/table/users_view"))
    tab.wait_for('document.querySelectorAll("#tbody tr").length > 0')
    before = _rows(tab)
    tab.set_hidden(True)
    tab.cdp.pump(6.0)  # 猶予 5 秒の後に切断する
    failed = tab.network("Network.loadingFailed")
    assert any(f.get("canceled") for f in failed), failed
    _request(server, "POST", ROOT + "/api/tables/users", {"name": "Hidden"})
    tab.cdp.pump(1.0)
    assert _rows(tab) == before  # 非表示中は接続していない
    tab.set_hidden(False)
    tab.wait_for(f'document.querySelectorAll("#tbody tr").length === {before + 1}')


def test_chart_view_renders_the_collapsed_table_lazily(server, tab):
    tab.goto(_url(server, "/table/products_view"))
    summary = 'document.querySelector("summary").innerText'
    tab.wait_for(f"/^表で見る\\(全 \\d+ 行\\)$/.test({summary})")
    assert _rows(tab) == 0  # 閉じている間は描かない
    count = int(tab.eval(f"{summary}.match(/\\d+/)[0]"))
    tab.eval('document.querySelector("details").open = true; 1')
    tab.wait_for(f'document.querySelectorAll("#tbody tr").length === {count}')


def test_polling_fallback_skips_unchanged_responses(server, tab):
    # EventSource の無い環境(古いブラウザ・プロキシ)ではポーリングになる
    tab.send(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": "delete window.EventSource;"},
    )
    tab.goto(_url(server, "/table/users_view"))
    tab.wait_for('document.querySelectorAll("#tbody tr").length > 0')
    tab.eval(
        "window.__mutations = 0; new MutationObserver((m) => window.__mutations +="
        ' m.length).observe(document.getElementById("tbody"), { childList: true });'
        " 1"
    )
    tab.cdp.pump(4.5)
    polls = [
        r
        for r in tab.network("Network.requestWillBeSent")
        if r["request"]["url"] == _url(server, "/api/views/users_view")
    ]
    assert len(polls) >= 2
    assert tab.eval("window.__mutations") == 0  # 応答が同じなら描き直さない


def test_dashboard_renders_kpis_status_and_charts(server, tab):
    tab.goto(_url(server, "/"))
    tab.wait_for('document.querySelectorAll("#kpi-grid .kpi-card").length === 2')
    tab.wait_for('document.getElementById("status-bar").innerText !== "読み込み中"')
    tab.wait_for('!!Chart.getChart(document.querySelector("#dashboard-grid canvas"))')
    href = tab.eval('document.querySelector("#kpi-grid a").getAttribute("href")')
    assert href.startswith(ROOT + "/table/")
    # 押すと画面が開くカード(KPI 2 枚とグラフ 1 枚)には「›」が付く
    arrows = "document.querySelectorAll(\"main a use[href='#i-right']\").length"
    assert tab.eval(arrows) == 3
    assert tab.errors() == []


def test_dashboard_shows_alerts_first_then_numbers_charts_and_links(server, tab):
    tab.goto(_url(server, "/"))
    tab.wait_for(
        'document.querySelector("#alert-banner .alert-item") !== null'
        ' && document.querySelector("#kpi-grid .kpi-card") !== null'
    )
    parts = tab.eval("""[...document.querySelectorAll(
        "main h1, #alert-banner, #kpi-grid, #dashboard-grid, main h2")]
        .map((el) => [el.id || el.innerText, el.getBoundingClientRect().top])
        .sort((a, b) => a[1] - b[1]).map(([name]) => name)""")
    assert parts == [
        "ダッシュボード",
        "alert-banner",
        "kpi-grid",
        "dashboard-grid",
        "そのほかの画面",
        "データ入力",
    ]
    assert tab.eval(MISSING_ICONS_JS) == []


#: 数字のカードの言葉: 目標に届いた・届かない・目標が無い・値が無い
KPIS = {
    "met": {"title": "保管率", "query": "SELECT 80", "unit": "%", "target": 75},
    "missed": {
        "title": "安全在庫割れ",
        "query": "SELECT 1",
        "unit": "品目",
        "target": 0,
        "higher_is_better": False,
        "link_view": "orders_summary",
    },
    "plain": {"title": "本日の出荷", "query": "SELECT 5754", "unit": "個"},
    "empty": {"title": "歩留まり", "query": "SELECT NULL", "unit": "%", "target": 95},
}


@pytest.mark.parametrize("page", ["/", "/kiosk"])
def test_kpi_cards_say_in_words_whether_the_target_is_met(server, tab, page):
    try:
        others = dict.fromkeys(_settings(server)["settings"]["kpis"])  # null で消す
        _save(server, kpis=others | KPIS)
        tab.goto(_url(server, page))
        tab.wait_for('document.querySelectorAll(".kpi-card").length === 4')
        cards = tab.eval("""[...document.querySelectorAll(".kpi-card")].map((card) =>
            [...card.children].map((line) => line.textContent))""")
        assert cards == [
            ["保管率", "80%", "達成 目標 75%以上"],
            ["安全在庫割れ", "1品目", "未達 目標 0 品目以下"],
            ["本日の出荷", "5754個"],
            ["歩留まり", "—", "データがありません"],
        ]
        colors = tab.eval("""[...document.querySelectorAll(".kpi-value")].map((value) =>
            getComputedStyle(value).color)""")
        assert colors[1] != colors[0] == colors[2]  # 目標に届かない値だけが赤い
        assert tab.eval(MISSING_ICONS_JS) == []
        assert tab.errors() == []
    finally:
        _reset_settings(server)


@pytest.mark.parametrize(
    ("page", "width", "height"),
    [
        ("/", 1440, 900),
        ("/", 1024, 768),
        ("/", 768, 1024),
        ("/", 390, 844),
        ("/?edit=1", 390, 844),
        ("/kiosk", 1920, 1080),
        ("/kiosk", 1080, 1920),
    ],
)
def test_long_numbers_stay_on_one_line_inside_their_cards(
    board, tab, page, width, height
):
    """途中で折り返すと、桁の少ない数に見える。"""
    numbers = [
        ("1,234", "円"),
        ("12,345,678", "円"),
        ("-123,456,789,012", "円"),
        ("1,234,567", "個(先月との差)"),
        ("987,654", ""),
    ]
    kpis = {
        f"n{i}": {
            "title": "売上",
            "query": f"SELECT {number.replace(',', '')}",
            "unit": unit,
            "format": "{:,.0f}",
        }
        for i, (number, unit) in enumerate(numbers)
    }
    _save(board, kpis=dict.fromkeys(("shipped", "received", "short")) | kpis)
    _screen(tab, width, height, mobile=width < 600)
    if "edit" in page:
        _login_as_admin(tab, board, page)
    else:
        tab.goto(_url(board, page))
    tab.wait_for(f"document.querySelectorAll('.kpi-value').length === {len(numbers)}")
    # [文字, 数字も単位も 1 行でカードに収まるか, 単位が数字の横にあるか, 数字の大きさ(比)]
    seen = tab.eval("""[...document.querySelectorAll(".kpi-value")].map((value) => {
        const edge = value.getBoundingClientRect().right;
        const boxes = [...value.children].map((part) => [...part.getClientRects()]);
        const size = (el) => parseFloat(getComputedStyle(el).fontSize);
        return [value.textContent,
                boxes.every((lines) => lines.length === 1 && lines[0].right <= edge),
                boxes.length === 1 || boxes[1][0].left >= boxes[0][0].right,
                size(value.firstChild) / size(value)]; })""")
    assert [card[:2] for card in seen] == [[n + unit, True] for n, unit in numbers]
    assert all(card[2] for card in seen if "先月との差" not in card[0])
    sizes = [card[3] for card in seen]
    assert sizes[0] == 1  # 収まる数字は、小さくしない
    assert min(sizes) * (30 if page != "/kiosk" else 40) > 11
    assert tab.eval("document.documentElement.scrollWidth") <= width
    # 見積もりより幅の広い書体でも、数字の途中では折り返さない
    lines = """[...document.querySelectorAll(".kpi-value")].map((value) =>
        value.firstChild.getClientRects().length)"""
    tab.eval("document.body.style.letterSpacing = '0.2em'; 1")
    assert tab.eval(lines) == [1] * len(numbers)


def test_kiosk_rotates_through_the_views(server, tab):
    tab.goto(_url(server, "/kiosk"))
    seen = []
    deadline = time.monotonic() + 7
    while time.monotonic() < deadline:
        title = tab.eval('document.getElementById("kiosk-title").textContent')
        if not seen or seen[-1] != title:
            seen.append(title)
        tab.cdp.pump(0.25)
    assert len(set(seen)) >= 3, seen
    assert tab.errors() == []


def test_kiosk_goes_to_the_view_with_a_critical_alert_and_stays(server, tab):
    """3 つ目のビューに重大なアラートが出ている間は、そこを映し続ける(切り替えは 2 秒ごと)。"""
    title = 'document.getElementById("kiosk-title").textContent'
    try:
        _change_alert(server, level="critical")
        tab.goto(_url(server, "/kiosk"))
        tab.wait_for(
            f'{title} === "注文サマリー"'
            ' && document.body.classList.contains("alert-critical")'
        )
        shown = set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            shown.add(tab.eval(title))
            tab.cdp.pump(0.25)
        assert shown == {"注文サマリー"}
        assert tab.errors() == []
    finally:
        _reset_settings(server)


def test_kiosk_follows_the_alert_display(server, tab):
    """重大なアラートの間も、設定で切り替えを続け、枠とランプを点いたままにできる。"""
    title = 'document.getElementById("kiosk-title").textContent'
    try:
        _change_alert(server, level="critical")
        _save(server, alert_display={"hold_kiosk": False, "blink": False})
        tab.goto(_url(server, "/kiosk"))
        tab.wait_for('document.body.classList.contains("alert-critical")')
        frame, shadow, light = tab.eval("""(() => {
            const style = (id) => getComputedStyle(document.getElementById(id));
            return [style("kiosk").animationName, style("kiosk").boxShadow,
                    style("status-light").animationName]; })()""")
        assert (frame, light) == ("none", "none")
        assert "inset" in shadow, shadow
        seen = set()
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            seen.add(tab.eval(title))
            tab.cdp.pump(0.25)
        assert len(seen) >= 3, seen
        assert tab.errors() == []
    finally:
        _reset_settings(server)


def test_kiosk_uses_the_full_screen_width(server, tab):
    tab.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
    )
    tab.goto(_url(server, "/kiosk"))
    width = tab.eval('document.getElementById("kiosk").getBoundingClientRect().width')
    assert width == 1440
    assert tab.errors() == []


def test_number_columns_are_right_aligned_with_their_headers(server, tab):
    """id は先頭の列、user は文字の列、amount は数の列(config.py では align="center")。"""

    def aligns():
        tab.goto(_url(server, "/table/orders_summary"))
        tab.wait_for('document.querySelectorAll("#tbody tr").length > 0')
        return tab.eval("""Object.fromEntries(
            [...document.querySelectorAll("#thead-row th")].map((th, i) => [th.textContent,
              [th, ...document.querySelectorAll(`#tbody td:nth-child(${i + 1})`)]
                .map((cell) => getComputedStyle(cell).textAlign)]))""")

    assert set(aligns()["amount"]) == {"center"}
    try:
        no_align = {"styles": {"amount": {"align": None}}}
        _save(server, views={"orders_summary": no_align})
        found = aligns()
        assert set(found["amount"]) == {"right"}
        assert "right" not in found["user"] + found["id"]
    finally:
        _reset_settings(server)


#: 1440x900 の画面で 1 画面に見えるテーブルの行数の下限。現場の人はテーブルを
#: ひと目で読むので行の密度を落とさない。
MIN_VISIBLE_ROWS = 20


def test_table_shows_enough_rows_at_1440x900(server, tab):
    """1440x900 でヘッダーが最も高いテーブルの画面でも、スクロールせずに 20 行以上見える。"""
    for _ in range(MIN_VISIBLE_ROWS * 2):
        status, _ = _request(
            server,
            "POST",
            ROOT + "/api/tables/orders",
            {"user_id": 1, "product_id": 1, "amount": 1},
        )
        assert status == 201
    tab.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
    )
    tab.goto(_url(server, "/table/orders_summary"))
    tab.wait_for(
        'document.querySelectorAll("#tbody tr").length'
        f" >= {MIN_VISIBLE_ROWS * 2}"
        ' && !!document.querySelector("#alert-banner .alert-item")'
    )
    rows = tab.eval("""(() => {
        const wrap = document.querySelector(".table-wrap").getBoundingClientRect();
        const bottom = Math.min(window.innerHeight, wrap.bottom);
        const rows = [...document.querySelectorAll("#tbody tr")]
            .map((tr) => tr.getBoundingClientRect());
        return { visible: rows.filter((r) => r.bottom <= bottom).length,
                 height: rows[0].height }; })()""")
    assert rows["visible"] >= MIN_VISIBLE_ROWS, (
        f"{rows['visible']} 行しか見えない(行の高さ {rows['height']}px)"
    )


def test_form_submit_inserts_a_row(server, tab):
    _, body = _request(server, "GET", ROOT + "/api/tables/orders?limit=1000")
    before = len(json.loads(body)["data"])
    tab.goto(_url(server, "/form/orders"))
    tab.eval("""(() => { document.getElementById("f-user_id").value = "2";
           document.getElementById("f-product_id").value = "1";
           document.getElementById("f-amount").value = "9";
           document.querySelector(".btn-submit").click(); return 1; })()""")
    tab.wait_for(
        'document.getElementById("form-message").textContent === "登録しました"'
    )
    _, body = _request(server, "GET", ROOT + "/api/tables/orders?limit=1000")
    assert len(json.loads(body)["data"]) == before + 1


def test_form_for_a_text_key_table_adds_a_row_with_that_key(server, tab):
    tab.goto(_url(server, "/form/locations"))
    labels = tab.eval('[...document.querySelectorAll("label")].map(l => l.innerText)')
    assert labels == ["棚番 必須", "zone", "cold"]
    assert tab.eval('document.getElementById("f-code").required') is True
    tab.eval("""(() => { document.getElementById("f-code").value = "A-01-03";
           document.getElementById("f-zone").value = "冷蔵";
           document.getElementById("f-cold").click();
           document.querySelector(".btn-submit").click(); return 1; })()""")
    tab.wait_for(
        'document.getElementById("form-message").textContent === "登録しました"'
    )
    status, body = _request(server, "GET", ROOT + "/api/tables/locations/A-01-03")
    assert status == 200
    row = {"code": "A-01-03", "zone": "冷蔵", "cold": True}
    assert json.loads(body)["data"] == row


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_cells_with_only_a_background_class_stay_readable(server, tab, theme):
    """config の css_class が bg-* だけ(文字色クラスなし)でも、どちらのテーマでも読める。"""
    tab.goto(_url(server, "/table/users_view"))
    tab.eval(f'localStorage.setItem("monitor-theme", "{theme}")')
    tab.goto(_url(server, "/table/users_view"))
    tab.wait_for('document.querySelectorAll("#tbody tr").length > 0')
    classes = [
        "bg-primary",
        "bg-secondary",
        "bg-success",
        "bg-danger",
        "bg-warning",
        "bg-info",
        "bg-light",
        "bg-dark",
    ]
    tab.eval(f"""(() => {{ const tr = document.createElement("tr");
          {json.dumps(classes)}.forEach((c) => {{ const td = document.createElement("td");
            td.className = c; td.textContent = c; tr.appendChild(td); }});
          document.getElementById("tbody").appendChild(tr); return 1; }})()""")
    result = tab.eval(CONTRAST_JS)
    assert result["theme"] == theme
    assert result["failing"] == [], result["failing"]


# ---------------------------------------------------------------------------
# 取得が返らない・描画に失敗する・データが更新され続けるときの振る舞い
# ---------------------------------------------------------------------------
def _kiosk_state(tab: Tab) -> str:
    return tab.eval(
        'document.getElementById("kiosk-title").textContent + "|"'
        ' + document.getElementById("status-light").className'
    )


def test_kiosk_keeps_rotating_when_a_request_never_returns(server, tab):
    """応答が返らない要求(サーバー機の電源断など)で、取得もローテーションも止まらない。

    poll は前回の取得が終わるまで次を始めないので、getJson が打ち切らないと画面が
    古いまま固まり、stale の表示も出ない。
    """
    tab.goto(_url(server, "/kiosk"))
    tab.wait_for('document.getElementById("kiosk-title").textContent.length > 0')
    # 既定 60 秒を短くして確かめる(ローテーション 2 秒より十分短く)
    tab.eval("MonitorCore.REQUEST_TIMEOUT_MS = 800; 1")
    tab.send(
        "Fetch.enable",
        {"patterns": [{"urlPattern": "*/api/views/*", "requestStage": "Request"}]},
    )
    seen: set[str] = set()
    held: list[str] = []
    passed = 0
    states = [_kiosk_state(tab)]
    deadline = time.monotonic() + 9
    while time.monotonic() < deadline:
        tab.cdp.pump(0.1)
        for event in tab.network("Fetch.requestPaused"):
            request_id = event["requestId"]
            if request_id in seen:
                continue
            seen.add(request_id)
            if not held:
                held.append(request_id)  # 最初の 1 件は返さない
            else:
                passed += 1
                tab.send("Fetch.continueRequest", {"requestId": request_id})
        state = _kiosk_state(tab)
        if state != states[-1]:
            states.append(state)
    tab.send("Fetch.disable")
    titles = {s.split("|")[0] for s in states}
    assert held and passed >= 2, (held, passed)
    assert any("stale" in s for s in states), states  # 打ち切りを stale で示す
    assert len(titles) >= 3, states  # ローテーションも続く


def test_polling_redraws_after_a_failed_render(server, tab):
    """描画に失敗した応答を「変化なし」扱いにせず、次の取得で描き直す。"""
    tab.send(
        "Page.addScriptToEvaluateOnNewDocument",
        {
            "source": """
            delete window.EventSource;
            window.__failures = 1;
            let table;
            Object.defineProperty(window, "MonitorTable", { configurable: true,
              get() { return table; },
              set(value) {
                const render = value.render;
                value.render = function () {
                  if (window.__failures > 0) { window.__failures -= 1; throw new Error("boom"); }
                  return render.apply(this, arguments);
                };
                table = value;
              } });
            """
        },
    )
    tab.goto(_url(server, "/table/users_view"))
    tab.wait_for("window.__failures === 0")
    tab.wait_for('document.querySelectorAll("#tbody tr").length > 0', timeout=10)
    status = tab.eval('document.getElementById("status").className')
    assert status == "status live"


def test_kiosk_progress_bar_is_not_reset_by_data_updates(server, tab):
    """進行バーはビューの切替で最初から流れる。データの更新(数秒ごと)では戻さない。"""
    tab.send(
        "Page.addScriptToEvaluateOnNewDocument",
        {
            "source": """
            new MutationObserver(function () {
              const el = document.getElementById("kiosk");
              if (el) el.dataset.refreshInterval = "400";  // 更新をローテーションより速く
            }).observe(document, { childList: true, subtree: true });
            """
        },
    )
    stop = threading.Event()

    def insert_rows():
        n = 0
        while not stop.is_set():
            n += 1
            _request(server, "POST", ROOT + "/api/tables/users", {"name": f"p{n}"})
            stop.wait(0.15)

    worker = threading.Thread(target=insert_rows, daemon=True)
    worker.start()
    try:
        tab.goto(_url(server, "/kiosk"))
        widths: dict[str, float] = {}
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            title, fraction = tab.eval("""(() => {
                const bar = document.getElementById("kiosk-progress-fill");
                return [document.getElementById("kiosk-title").textContent,
                        bar.getBoundingClientRect().width
                          / bar.parentElement.getBoundingClientRect().width]; })()""")
            widths[title] = max(widths.get(title, 0.0), fraction)
            tab.cdp.pump(0.05)
    finally:
        stop.set()
        worker.join(5)
    users = [t for t in widths if "ユーザー" in t]
    assert users, widths
    # データ更新(0.4 秒ごと)のたびに戻ると 2 秒のバーは 2 割程度で止まる
    assert widths[users[0]] > 0.6, widths


def test_empty_alert_banner_stays_in_the_accessibility_tree(server, tab):
    """アラートが無い間もライブリージョンを残す(最初のアラートも polite で読み上げられる)。"""
    tab.goto(_url(server, "/table/users_view"))
    probe = tab.eval("""(() => {
        const real = document.getElementById("alert-banner");
        const el = document.createElement("div");
        el.id = "probe-banner"; el.className = "alert-banner";
        el.setAttribute("aria-live", "polite"); el.hidden = true;
        real.parentNode.insertBefore(el, real);
        const next = el.nextElementSibling, top = next.getBoundingClientRect().top;
        window.__probe = MonitorAlerts.create(el);
        window.__probe.update([]);
        const r = el.getBoundingClientRect();
        return { hidden: el.hidden, live: el.getAttribute("aria-live"),
                 area: r.width * r.height,
                 shift: next.getBoundingClientRect().top - top }; })()""")
    assert (probe["hidden"], probe["live"], probe["shift"]) == (False, "polite", 0)
    assert probe["area"] <= 1, probe  # 見えず、場所も取らない
    tab.send("DOM.enable")
    tab.send("Accessibility.enable")
    root = tab.send("DOM.getDocument", {"depth": 0})["root"]["nodeId"]
    node_id = tab.send(
        "DOM.querySelector", {"nodeId": root, "selector": "#probe-banner"}
    )["nodeId"]
    node = tab.send(
        "Accessibility.getPartialAXTree", {"nodeId": node_id, "fetchRelatives": False}
    )["nodes"][0]
    live = {p["name"]: p["value"]["value"] for p in node.get("properties", [])}
    assert node["ignored"] is False and live.get("live") == "polite", node
    tab.eval(
        'window.__probe.update([{view: "v", column: "c", level: "critical",'
        ' message: "m", count: 1}]); 1'
    )
    banner = tab.eval("""(() => { const el = document.getElementById("probe-banner");
        return [el.getAttribute("role"), el.getAttribute("aria-live"),
                el.getBoundingClientRect().height > 10]; })()""")
    assert banner == ["alert", "assertive", True]


# ---------------------------------------------------------------------------
# アラートの行(ダッシュボード・表のページ・大型表示で共通)
# ---------------------------------------------------------------------------
ALERT_MESSAGE = "注文数量が上限を超えました"


def _settings(server: int) -> dict:
    """設定ページが読む内容(GET /api/settings)。"""
    status, body = _request(server, "GET", ROOT + "/api/settings", headers=ADMIN)
    assert status == 200
    return json.loads(body)


def _save(server: int, **changes) -> None:
    """渡した項目だけを変えて保存する。後で _reset_settings を呼んで戻す。"""
    body = {"settings": changes, "revision": _settings(server)["revision"]}
    status, _ = _request(server, "PATCH", ROOT + "/api/settings", body, headers=ADMIN)
    assert status == 200


def _change_alert(server: int, **changes) -> None:
    """注文サマリーのアラートのルールを変える。後で _reset_settings を呼んで戻す。"""
    alerts = _settings(server)["settings"]["alerts"]
    alerts[0].update(changes)
    _save(server, alerts=alerts)


def test_dashboard_shows_an_alert_with_its_severity_and_a_link(server, tab):
    tab.goto(_url(server, "/"))
    tab.wait_for('document.querySelector("#alert-banner .alert-item") !== null')
    row = tab.eval(
        """(() => { const row = document.querySelector("#alert-banner .alert-item");
        const link = row.querySelector("a");
        return [row.innerText, link.innerText, link.getAttribute("href")]; })()"""
    )
    assert "注意" in row[0] and ALERT_MESSAGE in row[0]
    assert row[1:] == ["注文サマリー", ROOT + "/table/orders_summary"]
    assert tab.eval('document.getElementById("no-alerts").hidden') is True
    status = tab.eval('document.getElementById("status-bar").innerText')
    assert status.startswith("最終更新") and ALERT_MESSAGE not in status

    # アラートのもとの画面では、自分へのリンクを出さない
    tab.goto(_url(server, "/table/orders_summary"))
    tab.wait_for('document.querySelector("#alert-banner .alert-item") !== null')
    assert tab.eval('document.querySelector("#alert-banner a")') is None
    assert tab.errors() == []


def test_dashboard_shows_the_alerts_even_without_its_charts(server, tab):
    """グラフのスクリプトを読めなかったとき(読み込みがサーバーの再起動と重なったなど)。"""
    tab.send("Network.enable")
    tab.send("Network.setBlockedURLs", {"urls": ["*/chart-view.js*"]})
    tab.goto(_url(server, "/"))
    tab.wait_for('document.querySelector("#alert-banner .alert-item") !== null')
    assert tab.eval("typeof window.MonitorChart") == "undefined"


def test_dashboard_says_no_alerts_only_while_it_can_tell(server, tab):
    """アラートが無いときの 1 行は、データを取れなくなったら消す。"""
    shown = '!document.getElementById("no-alerts").hidden'
    status = 'document.getElementById("status-bar").innerText'
    try:
        _change_alert(server, value=999999)
        tab.goto(_url(server, "/"))
        tab.wait_for(shown)
        assert tab.eval('document.getElementById("no-alerts").innerText.trim()') == (
            "アラートはありません"
        )
        tab.eval("""window.__fetch = window.fetch;
            window.fetch = () => Promise.reject(new Error("offline")); 1""")
        # 数字のカードやグラフが先に失敗すると、アラートの行はその後で消える
        tab.wait_for(f'{status}.includes("データを更新できません") && !({shown})')
        tab.eval("window.fetch = window.__fetch; 1")
        tab.wait_for(f'{shown} && {status}.startsWith("最終更新")', timeout=15)
    finally:
        _reset_settings(server)


def test_page_of_a_view_that_cannot_be_read_still_shows_the_alerts(charts, tab):
    """この表のデータが来なくても、ほかの画面の重大なアラートと、確認できないことを知らせる。"""
    unread = {"view": "broken", "column": "a", "op": ">", "value": 0}
    usage = {**unread, "view": "usage", "level": "critical", "message": "使い過ぎ"}

    def alerts() -> list[dict]:
        return json.loads(_request(charts, "GET", ROOT + "/api/alerts")[1])["alerts"]

    try:
        _save(charts, alerts=[unread, usage])
        deadline = time.monotonic() + 10
        while len(alerts()) < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        tab.goto(_url(charts, "/table/broken"))
        tab.wait_for('document.querySelectorAll("#alert-banner .alert-item").length')
        text = tab.eval('document.getElementById("alert-banner").innerText')
        assert "使い過ぎ" in text and "確認できないアラートがあります" in text
    finally:
        _reset_settings(charts)


def test_dashboard_and_table_follow_the_alert_display(server, tab):
    """まとめる設定では 1 行に、出さない設定では「出していない」ことだけを書いた 1 行にする。"""
    banner = 'document.getElementById("alert-banner").innerText'
    price = {"view": "products_view", "column": "price", "op": ">", "value": 0}
    try:
        [rule] = _settings(server)["settings"]["alerts"]
        _save(
            server,
            alerts=[rule, {**price, "message": "価格の確認"}],
            alert_display={"warning": "summary"},
        )
        tab.goto(_url(server, "/"))
        tab.wait_for(f'{banner}.includes("ほか 1 件")')
        rows = 'document.querySelectorAll("#alert-banner > ul > li").length'
        assert tab.eval(rows) == 1
        tab.eval('document.querySelector("#alert-banner summary").click(); 1')
        assert ALERT_MESSAGE in tab.eval(banner) and "価格の確認" in tab.eval(banner)

        # 開いている画面は自分で読み直す。その途中はまだ body が無い
        _save(server, alert_display={"warning": "off"})
        tab.wait_for(
            "document.body?.innerText"
            '.includes("画面に出さない設定のアラートが 2 件あります")',
            timeout=15,
        )
        assert tab.eval(banner) == ""
        assert tab.eval('document.getElementById("no-alerts").hidden') is True

        tab.goto(_url(server, "/table/users_view"))
        tab.wait_for('document.querySelectorAll("#tbody tr").length > 0')
        assert tab.eval(banner) == ""
        assert tab.errors() == []
    finally:
        _reset_settings(server)


#: すべての重大さと、6 行目からのたたみを含むアラート
MANY_ALERTS = [
    {
        "view": f"view_{i}",
        "view_title": "画面の名前",
        "column": "c",
        "level": level,
        "message": "長めの文でも 390px の幅に収まることを確かめるためのアラートの文",
        "count": 3,
    }
    for i, level in enumerate(["critical", "warning", "info"] * 3)
]


def _draw_many_alerts(tab: Tab, page: str) -> None:
    """5 行と、たたんだ残りを開いたもの(大型表示では、残りの件数の文)を出す。"""
    tab.wait_for('document.querySelector("#alert-banner .alert-item") !== null')
    opts = "{ links: false }" if page == "/kiosk" else "{}"
    # 画面も自分のアラートを同じ場所に描き直すので、写しと入れ替えて、そちらに描く
    tab.eval(f"""const own = document.getElementById("alert-banner"), copy = own.cloneNode(false);
        own.replaceWith(copy);
        MonitorAlerts.create(copy, {opts}).update({json.dumps(MANY_ALERTS)});
        document.querySelectorAll("#alert-banner details").forEach((d) => (d.open = true));
        1""")
    assert tab.eval('document.querySelector("#alert-banner .alert-more").innerText')


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("page", ["/", "/kiosk"])
def test_alert_rows_are_readable_in_both_themes(server, tab, page, theme):
    tab.goto(_url(server, page))
    tab.eval(f'document.documentElement.setAttribute("data-theme", "{theme}")')
    _draw_many_alerts(tab, page)
    result = tab.eval(CONTRAST_JS)
    assert result["theme"] == theme
    assert result["failing"] == [], result["failing"]


@pytest.mark.parametrize(
    ("page", "width", "height"),
    [("/", 390, 844), ("/kiosk", 390, 844), ("/kiosk", 768, 1024)],
)
def test_alert_rows_take_two_lines_on_a_narrow_screen(server, tab, page, width, height):
    """スマホと縦長の大型表示: 重大さと画面の名前の下に文が来る。横にはみ出さない。"""
    tab.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": True},
    )
    tab.goto(_url(server, page))
    _draw_many_alerts(tab, page)
    level, text, source, page_width = tab.eval("""(() => {
        const row = document.querySelector("#alert-banner .alert-item");
        const box = (name) => row.querySelector(name).getBoundingClientRect().toJSON();
        return [box(".alert-level"), box(".alert-text"), box(".alert-source"),
                document.documentElement.scrollWidth]; })()""")
    assert source["left"] > level["right"] and source["top"] < level["bottom"]
    assert text["top"] >= max(level["bottom"], source["bottom"])
    assert page_width <= width


# ---------------------------------------------------------------------------
# グラフ(ダッシュボード・表のページ・大型表示で共通)
# ---------------------------------------------------------------------------
#: デモに無い状態(下限・1 行だけ・日付の軸・壊れた SQL・0 行・長い表)を 1 つずつ持つ設定
CHART_CONFIG = """
from datetime import date

from monitor_app import ChartDef, MonitorConfig, TableDef, ViewDef


def rows(*values):
    return " UNION ALL ".join(f"SELECT '{x}' AS x, {a} AS a" for x, a in values)


usage = rows(*zip("ABCDEFGH", [70, 98, 60, 80, 75, 85, 66, 72]))
days = rows(*((f"{date.today().year}-12-{day}", a) for day, a in ((19, 90), (20, 90), (21, 50))))
breads = rows(*((name, 9) for name in ["食パン", "クロワッサン", "あんパン", "カレーパン",
    "メロンパン", "バゲット", "とても長い名前の季節限定のパン"]))
bar = ChartDef(type="bar", x="x", y="a", ucl=90)
config = MonitorConfig(
    tables={"t": TableDef(columns={"id": "int"}, primary_key="id")},
    views={
        "usage": ViewDef(
            query=usage, chart=ChartDef(type="bar", x="x", y="a", ucl=90, lcl=65)
        ),
        "days": ViewDef(
            query=days, chart=ChartDef(type="line", x="x", y="a", ucl=95, lcl=20)
        ),
        "one": ViewDef(query=rows(("A", 40)), chart=bar),
        "breads": ViewDef(query=breads, chart=ChartDef(type="bar", x="x", y="a")),
        "broken": ViewDef(query="SELECT nope AS x, 1 AS a FROM t", chart=bar),
        "empty": ViewDef(query=rows(("A", 1)) + " LIMIT 0", chart=bar),
        "empty_table": ViewDef(query=rows(("A", 1)) + " LIMIT 0"),
        "long": ViewDef(query=rows(*((i, i) for i in range(60)))),
        "short": ViewDef(query=rows(*((i, i) for i in range(3)))),
    },
)
"""
#: 画面の最初のグラフ(大型表示では、映しているグラフ)
CHART = (
    'Chart.getChart(document.querySelector(".kiosk-chart-card.active canvas")'
    ' || document.querySelector(".chart canvas"))'
)


@pytest.fixture(scope="module")
def charts(tmp_path_factory):
    project = tmp_path_factory.mktemp("charts")
    (project / "config.py").write_text(CHART_CONFIG, encoding="utf-8")
    env = helpers.child_env(MONITOR_ROOT_PATH=ROOT, MONITOR_ADMIN_KEY=ADMIN_KEY)
    with _running(project, env) as port:
        yield port


def _open_chart(tab: Tab, port: int, page: str) -> None:
    tab.goto(_url(port, page))
    tab.wait_for(f"!!{CHART}")


def _gap(tab: Tab, color: str, value: float, points=None, near: int = 40) -> int:
    """縦軸の value の高さを横に見て、色 color(CSS 変数)が途切れる長さの最大(px)。

    見るのはグラフの端から端まで。points=(i, j) なら i 番目の点から j 番目の点まで。
    near は、同じ色とみなす差(細い線は、にじんで薄くなる)。
    """
    return tab.eval(f"""(() => {{
        const chart = {CHART}, {{ x, y }} = chart.scales;
        const [from, to] = {json.dumps(points)}?.map((i) => x.getPixelForValue(i))
            ?? [chart.chartArea.left, chart.chartArea.right];
        const width = Math.max(1, to - from);
        const css = getComputedStyle(document.documentElement).getPropertyValue("{color}");
        const want = css.trim().match(/[0-9a-f]{{2}}/gi).map((hex) => parseInt(hex, 16));
        const row = Math.floor(y.getPixelForValue({value}));
        const {{ data }} = chart.ctx.getImageData(from, row, width, 1);
        let gap = 0, longest = 0;
        for (let i = 0; i < data.length; i += 4) {{
            const same = want.every((v, k) => Math.abs(data[i + k] - v) <= {near});
            gap = same ? 0 : gap + 1;
            longest = Math.max(longest, gap);
        }}
        return longest; }})()""")


def test_bars_are_as_long_as_their_values(charts, tab):
    """棒は 0 から始まる(縦軸が最小値から始まると、最も低い棒が消える)。"""
    _open_chart(tab, charts, "/table/usage")
    values, lengths = tab.eval(f"""(() => {{
        const chart = {CHART}, bottom = chart.chartArea.bottom;
        return [chart.data.datasets[0].data,
                chart.getDatasetMeta(0).data.map((bar) => bottom - bar.y)]; }})()""")
    expected = [value / max(values) for value in values]
    ratios = [length / max(lengths) for length in lengths]
    assert ratios == pytest.approx(expected, abs=0.01)


def test_cards_name_every_bar_that_has_room(charts, tab):
    """上限を越えた棒が、どれなのか分かる。"""
    _open_chart(tab, charts, "/")
    names = tab.eval(f"{CHART}.scales.x.ticks.map((tick) => tick.label)")
    assert names == list("ABCDEFGH")


@pytest.mark.parametrize("width", [390, 1280])
def test_every_bar_keeps_its_name_when_the_names_are_long(charts, tab, width):
    tab.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": width, "height": 900, "deviceScaleFactor": 1, "mobile": False},
    )
    tab.goto(_url(charts, "/"))
    chart = """[...document.querySelectorAll(".chart canvas")].map((c) => Chart.getChart(c))
        .find((c) => c?.data.labels.includes("食パン"))"""
    tab.wait_for(f"!!{chart}")
    names, height, plot = tab.eval(f"""(() => {{ const c = {chart};
        return [c.scales.x.ticks.map((tick) => tick.label), c.height,
                c.chartArea.bottom - c.chartArea.top]; }})()""")
    assert names[:6] == [
        "食パン",
        "クロワッサン",
        "あんパン",
        "カレーパン",
        "メロンパン",
        "バゲット",
    ]
    assert len(names) == 7 and names[6] == "とても長…のパン"  # 末尾の違いも分かる
    assert plot > height / 2  # 名前が図を押しつぶさない


def test_names_that_cannot_all_fit_leave_the_height_to_the_bars(charts, tab):
    """棒が多すぎるカードでは、名前を斜めにしても入らないので、横書きのまま間を省く。"""
    _open_chart(tab, charts, "/")
    names = [f"とても長い品名 {i}" for i in range(40)]
    share, slope = tab.eval(f"""(() => {{
        const box = document.createElement("div");
        document.querySelector(".chart").parentElement.append(box);
        const made = MonitorChart.create(box, {{ type: "bar", x: "x", y: "a" }}, {{ compact: true }});
        made.update({{ data: {json.dumps(names)}.map((x) => ({{ x, a: 1 }})) }});
        const c = Chart.getChart(box.querySelector("canvas"));
        return [(c.chartArea.bottom - c.chartArea.top) / c.height,
                c.scales.x.labelRotation]; }})()""")
    assert share > 0.7 and slope == 0


def test_names_are_all_slanted_or_all_level_at_any_width(charts, tab):
    """縦軸の数字が長くて図が狭いときも、斜めにしたのに名前が欠けることはない。"""
    _open_chart(tab, charts, "/")
    names = [f"とても長い品名 {i}" for i in range(16)]
    found = tab.eval(f"""(async () => {{
        const box = document.createElement("div");
        document.querySelector(".chart").parentElement.append(box);
        const made = MonitorChart.create(box, {{ type: "bar", x: "x", y: "a" }}, {{ compact: true }});
        made.update({{ data: {json.dumps(names)}.map((x, i) => ({{ x, a: i * 6543210 }})) }});
        const c = Chart.getChart(box.querySelector("canvas"));
        const found = [];
        for (let width = 240; width <= 700; width += 10) {{
            box.style.width = width + "px";
            c.resize();
            found.push([c.scales.x.ticks.length, c.scales.x.labelRotation > 0]);
        }}
        return found; }})()""")
    assert {count == 16 for count, slanted in found if slanted} == {True}
    assert not found[0][1] and found[-1][1]  # 狭いカードと広いカードの両方を見た


def test_single_bar_does_not_fill_the_chart(charts, tab):
    _open_chart(tab, charts, "/table/one")
    share = tab.eval(
        f"{CHART}.getDatasetMeta(0).data[0].width / {CHART}.chartArea.width"
    )
    assert share < 0.25


@pytest.mark.parametrize(
    ("view", "limit"),
    [("usage", 90), ("usage", 65), ("one", 90), ("days", 95), ("days", 20)],
)
def test_chart_limits_cross_the_whole_chart(charts, tab, view, limit):
    """上限・下限の点線は、越えた棒の上でも、行が 1 つでも、端から端まで見える。"""
    _open_chart(tab, charts, f"/table/{view}")
    assert _gap(tab, "--critical", limit) <= 8


def test_lines_go_straight_from_point_to_point(charts, tab):
    """同じ値の 2 点のあいだで線がふくらむと、越えていない上限を越えて見える。"""
    _open_chart(tab, charts, "/table/days")
    assert _gap(tab, "--series-1", 90, points=(0, 1)) <= 2


def _key(tab: Tab, key: str) -> None:
    """キーボードのキーを押して離す。"""
    code, text = {
        " ": (32, " "),
        "Enter": (13, "\r"),
        "Escape": (27, ""),
        "Tab": (9, ""),
    }[key]
    event = {"key": key, "code": key.strip() or "Space", "windowsVirtualKeyCode": code}
    tab.send("Input.dispatchKeyEvent", {"type": "keyDown", "text": text, **event})
    tab.send("Input.dispatchKeyEvent", {"type": "keyUp", **event})


def test_legend_button_hides_and_shows_its_line_by_keyboard(charts, tab):
    button = 'document.querySelectorAll(".chart-legend button")[1]'
    for view, top_without_limit in (("usage", 100), ("one", 40)):
        _open_chart(tab, charts, f"/table/{view}")
        assert tab.eval(f"{button}.innerText.trim()") == "上限 90"
        assert _gap(tab, "--critical", 90) <= 8
        tab.eval(f"{button}.focus(); 1")
        _key(tab, " ")
        assert tab.eval(f"{button}.getAttribute('aria-pressed')") == "false"
        assert _gap(tab, "--critical", 90) > 200
        # 消した上限のために、縦軸を広げておかない
        assert tab.eval(f"{CHART}.scales.y.max") == top_without_limit
        _key(tab, " ")
        assert tab.eval(f"{button}.getAttribute('aria-pressed')") == "true"
        assert _gap(tab, "--critical", 90) <= 8


#: ダッシュボードの見出しの横の、最終更新の時刻
UPDATED = 'document.getElementById("status-bar").innerText'
#: カードの名前 → 出ているもの(文か、"グラフ" か "表")
CARDS_JS = """Object.fromEntries(
    [...document.querySelectorAll(".dash-card")].map((card) => [
        card.querySelector("a").textContent,
        card.querySelector(".chart-message").innerText
            || (card.querySelector("table") ? "表" : "グラフ")]))"""


@pytest.fixture(params=["グラフ", "表"])
def cards(charts, request):
    """(charts のポート, そのダッシュボードのカードをすべてグラフで出すか表で出すか)。"""
    names = ["usage", "days", "one", "broken", "empty"]
    cards = [{"view": name, "as_table": request.param == "表"} for name in names]
    _save(charts, dashboard={"cards": cards})
    yield charts, request.param
    _reset_settings(charts)


def test_broken_view_does_not_stop_the_other_cards(cards, tab):
    port, drawn = cards
    tab.goto(_url(port, "/"))
    tab.wait_for(f'{CARDS_JS}.usage === "{drawn}"')
    assert tab.eval(CARDS_JS) == {
        "usage": drawn,
        "days": drawn,
        "one": drawn,
        "breads": "グラフ",  # 並びの設定に書いていない
        "broken": "データを取得できません",
        "empty": "データがありません",
    }
    tab.wait_for(f'{UPDATED}.startsWith("最終更新")')  # 古いデータは出ていない
    assert tab.errors() == []


#: 要求を送っても返事が来ないページ。window.__offline() で取得に失敗し、__online() で直る
STUCK_JS = """
    delete window.EventSource;  // 表のページも fetch で取得する
    const real = window.fetch;
    const waiting = [];
    window.fetch = () => new Promise((resolve, reject) => waiting.push(reject));
    window.__offline = () => {
        window.fetch = () => Promise.reject(new Error("offline"));
        waiting.forEach((reject) => reject(new Error("offline")));
    };
    window.__online = () => { window.fetch = real; };
"""


def test_cards_say_what_they_are_waiting_for(cards, tab):
    """「読み込み中」のまま残さない。取得できるようになったら描く。"""
    port, drawn = cards
    tab.send("Page.addScriptToEvaluateOnNewDocument", {"source": STUCK_JS})
    tab.goto(_url(port, "/"))
    assert set(tab.eval(CARDS_JS).values()) == {"読み込み中"}
    tab.eval("__offline(); 1")
    failed = '(text) => text === "データを取得できません"'
    tab.wait_for(f"Object.values({CARDS_JS}).every({failed})")
    tab.eval("__online(); 1")
    tab.wait_for(f'{CARDS_JS}.usage === "{drawn}"', timeout=15)


#: グラフや表の代わりに出ている文(出ていなければ "")
MESSAGE = '((el) => (el.hidden ? "" : el.innerText))(document.querySelector("%s"))'


@pytest.mark.parametrize(
    ("view", "place"), [("days", ".chart-message"), ("short", "#table-message")]
)
def test_page_says_when_the_first_request_fails(charts, tab, view, place):
    tab.send("Page.addScriptToEvaluateOnNewDocument", {"source": STUCK_JS})
    tab.goto(_url(charts, f"/table/{view}"))
    message = MESSAGE % place
    assert tab.eval(message) == "読み込み中"
    tab.eval("__offline(); 1")
    tab.wait_for(f'{message} === "データを取得できません"')
    tab.eval("__online(); 1")
    tab.wait_for(f'{message} === "" && {STATUS} === "自動更新中"', timeout=15)


def test_dashboard_tells_the_time_of_its_oldest_data(charts, tab):
    """アラートだけ取れていても、グラフを取れない間は、新しい時刻を出さない。"""
    tab.goto(_url(charts, "/"))
    tab.wait_for(f'{UPDATED}.startsWith("最終更新")')
    tab.eval("""window.__real = window.fetch;
        window.fetch = (url, init) => url.includes("/api/views/batch")
            ? Promise.reject(new Error("offline")) : window.__real(url, init); 1""")
    tab.wait_for(f'{UPDATED}.startsWith("データを更新できません(最終更新")')
    told = tab.eval(UPDATED)
    today = tab.eval("(new Date().getMonth() + 1) + '/' + new Date().getDate()")
    assert told.startswith(f"データを更新できません(最終更新 {today} ")
    tab.cdp.pump(2.5)  # この間も、アラートは取れている
    assert tab.eval(UPDATED) == told
    tab.eval("window.fetch = window.__real; 1")
    tab.wait_for(f'{UPDATED}.startsWith("最終更新")', timeout=15)


#: 壊れた JSON の行があると、table と chart の SQL が失敗する
NOTES_CONFIG = """
from monitor_app import ChartDef, MonitorConfig, TableDef, ViewDef

query = "SELECT id, json_extract(body, '$.a') AS a FROM notes ORDER BY id"
config = MonitorConfig(
    tables={"notes": TableDef(columns={"id": "int", "body": "str"}, primary_key="id")},
    views={
        "table": ViewDef(query=query),
        "chart": ViewDef(query=query, chart=ChartDef(type="bar", x="id", y="a")),
        "healthy": ViewDef(query="SELECT id FROM notes"),
    },
    refresh_interval_ms=500,
)
"""


def _write_note(port: int, body: str) -> None:
    path = ROOT + "/api/ingest/notes?on_conflict=update"
    status, _ = _request(port, "POST", path, {"id": 1, "body": body})
    assert status == 200


def test_page_says_when_its_sql_fails_and_goes_on_when_it_works(tmp_path, tab):
    (tmp_path / "config.py").write_text(NOTES_CONFIG, encoding="utf-8")
    with _running(tmp_path, helpers.child_env(MONITOR_ROOT_PATH=ROOT)) as port:
        for view, place in (("table", "#table-message"), ("chart", ".chart-message")):
            message = MESSAGE % place
            _write_note(port, "{")
            tab.goto(_url(port, f"/table/{view}"))
            tab.wait_for(f'{message} === "データを取得できません"')
            assert tab.eval(STATUS) == "データを取得できません"
            _write_note(port, '{"a": 5}')
            tab.wait_for(f'{message} === "" && {STATUS} === "自動更新中"')
            _write_note(port, "{")
            tab.wait_for(f'{STATUS} === "データを更新できません"')
            assert tab.eval(message) == ""  # 前のデータは残す
            _write_note(port, '{"a": 5}')
            tab.wait_for(f'{STATUS} === "自動更新中"')
    log = (tmp_path / "server.log").read_text(encoding="utf-8")
    assert log.count(f"GET {ROOT}/api/views/table/stream") == 1  # つないだまま


@pytest.fixture
def notes(tmp_path):
    """NOTES_CONFIG の 3 つの画面を、カードにしたダッシュボードのポート。"""
    (tmp_path / "config.py").write_text(NOTES_CONFIG, encoding="utf-8")
    env = helpers.child_env(MONITOR_ROOT_PATH=ROOT, MONITOR_ADMIN_KEY=ADMIN_KEY)
    with _running(tmp_path, env) as port:
        cards = [{"view": name} for name in ("chart", "table", "healthy")]
        _save(port, dashboard={"cards": cards})
        _write_note(port, '{"a": 5}')
        yield port


def test_card_keeps_its_data_while_its_sql_fails(notes, tab):
    tab.goto(_url(notes, "/"))
    tab.wait_for(f'{CARDS_JS}["chart"] === "グラフ"')
    fresh = tab.eval(CARDS_JS)
    assert fresh == {"chart": "グラフ", "table": "表", "healthy": "表"}
    _write_note(notes, "{")
    tab.wait_for(f'{CARDS_JS}["chartデータを更新できません"] === "グラフ"')
    told = tab.eval(UPDATED)
    assert told.startswith("データを更新できません(最終更新 ")
    tab.cdp.pump(1.5)  # この間も、healthy とアラートは取れている
    assert tab.eval(UPDATED) == told
    assert tab.eval(CARDS_JS) == {
        "chartデータを更新できません": "グラフ",
        "tableデータを更新できません": "表",
        "healthy": "表",
    }
    assert _texts(tab, ".dash-card td") == ["1", "5", "1"]  # 前のデータ
    pale = "(el) => getComputedStyle(el).opacity < 1"
    charts = '[...document.querySelectorAll(".dash-card .chart")]'
    assert tab.eval(f"{charts}.map({pale})") == [True, True, False]
    _write_note(notes, '{"a": 6}')
    tab.wait_for(f'{UPDATED}.startsWith("最終更新")')
    assert tab.eval(CARDS_JS) == fresh
    assert _texts(tab, ".dash-card td") == ["1", "6", "1"]
    assert tab.eval(f"{charts}.map({pale})") == [False, False, False]


def test_editor_says_which_card_cannot_be_updated(notes, tab):
    _login_as_admin(tab, notes, "/?edit=1")
    first_lines = """[...document.querySelectorAll(".dash-card")]
        .map((card) => card.innerText.split("\\n")[0])"""
    tab.wait_for(f'{first_lines}[2] === "id"')  # 題は、つまみの横に出す
    _write_note(notes, "{")
    tab.wait_for(f'{first_lines}[0] === "データを更新できません"')
    assert tab.eval(first_lines)[1:] == ["データを更新できません", "id"]


def test_page_goes_on_after_a_restart_of_the_server(tmp_path, tab):
    (tmp_path / "config.py").write_text(NOTES_CONFIG, encoding="utf-8")
    env = helpers.child_env(MONITOR_ROOT_PATH=ROOT)
    with _running(tmp_path, env) as port:
        tab.goto(_url(port, "/table/table"))
        tab.wait_for(f'{STATUS} === "自動更新中"')
    tab.wait_for(f'{STATUS} === "つなぎ直しています"')
    with _running(tmp_path, env, port=port):
        _write_note(port, '{"a": 5}')
        tab.wait_for(f'{STATUS} === "自動更新中"', timeout=15)
        assert (
            tab.eval('document.querySelector("#tbody td:last-child").innerText') == "5"
        )


def test_chart_follows_the_theme(charts, tab):
    """テーマを切り替えると棒の色も替わり、凡例と文はどちらのテーマでも読める。"""
    _open_chart(tab, charts, "/")
    tab.eval('document.querySelectorAll(".chart-key")[1].click(); 1')  # 消した線の凡例
    for theme in ("light", "dark"):
        result = tab.eval(CONTRAST_JS)
        assert result["theme"] == theme
        assert result["failing"] == [], result["failing"]
        assert _gap(tab, "--series-1", 30, points=(0, 0), near=2) == 0
        tab.eval('document.getElementById("theme-toggle").click(); 1')


def _open_wall(tab: Tab, port: int, width: int, height: int) -> None:
    tab.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
    )
    _open_chart(tab, port, "/kiosk")


def test_expired_login_leads_to_the_login_page_and_back_to_the_wall(tmp_path, tab):
    (tmp_path / "config.py").write_text(CHART_CONFIG, encoding="utf-8")
    env = helpers.child_env(
        MONITOR_ROOT_PATH=ROOT, MONITOR_API_KEY=ADMIN_KEY, MONITOR_PROTECT_READS="true"
    )
    with _running(tmp_path, env) as port:
        _login_as_admin(tab, port, "/kiosk")
        tab.eval("performance.now = () => 60001; 1")  # 開いてから 1 分たった
        tab.send("Network.clearBrowserCookies")
        tab.wait_for(f'location.pathname === "{ROOT}/login"')
        tab.wait_for("document.readyState === 'complete'")
        _send_admin_key(tab, "/kiosk")


def test_wall_chart_text_grows_with_the_screen(charts, tab):
    """大型表示では、軸の数字と凡例も画面の高さに合わせて大きくなる。"""
    sizes = []
    for scale in (1, 2):
        _open_wall(tab, charts, 1920 * scale, 1080 * scale)
        sizes.append(
            tab.eval(f"""[{CHART}.scales.x.height,
            document.querySelector(".active .chart-key").offsetHeight]""")
        )
    small, big = sizes  # 余白の長さは変わらないので、ちょうど 2 倍にはならない
    assert big[0] > small[0] * 1.5 and big[1] > small[1] * 1.5, sizes


def test_wall_text_is_as_big_on_a_screen_turned_upright(charts, tab):
    """同じ画面なら、横に置いても縦に置いても文字の大きさは同じ。"""
    sizes = []
    for width, height in ((1920, 1080), (1080, 1920)):
        _open_wall(tab, charts, width, height)
        _press_pill(tab, "long")
        tab.wait_for('!!document.querySelector("#tbody td")')
        sizes.append(
            tab.eval("""["h1", ".kiosk-clock", "th", "#tbody td", ".view-pill"].map((name) =>
                getComputedStyle(document.querySelector(name)).fontSize)""")
        )
    assert sizes[0] == sizes[1]


def test_nobody_can_hide_a_line_on_the_wall(charts, tab):
    """大型表示の凡例は押せない(誰かが触って消した線は、戻す人がいない)。"""
    _open_wall(tab, charts, 1920, 1080)
    assert _texts(tab, ".active .chart-key") == ["a", "上限 90", "下限 65"]
    assert tab.eval('document.querySelectorAll(".kiosk-main button").length') == 0


def _press_pill(tab: Tab, title: str) -> None:
    """大型表示の下に並ぶ名前を押して、そのビューが出るのを待つ。"""
    tab.eval(f"""[...document.querySelectorAll(".view-pill")]
        .find((pill) => pill.textContent === {json.dumps(title)}).click(); 1""")
    tab.wait_for(
        f'document.getElementById("kiosk-title").textContent === {json.dumps(title)}'
    )


def _wall_table(tab: Tab, all_rows: int, all_columns: int) -> tuple[int, int]:
    """大型表示の表で、見えている行と列の数。

    途中で切れて見えるものが無く、残りの数が表の下の「ほか …」と同じことも確かめる。
    """
    (rows, cut_rows), (columns, cut_columns), text, *others = tab.eval("""(() => {
        const area = document.querySelector(".kiosk-main");
        const edges = area.getBoundingClientRect();
        const note = document.getElementById("kiosk-more");
        const bottom = note.hidden ? edges.bottom : note.getBoundingClientRect().top;
        const count = (selector, from, to, edge) => {
            const boxes = [...document.querySelectorAll(selector)]
                .filter((el) => el.checkVisibility()).map((el) => el.getBoundingClientRect());
            return [boxes.filter((box) => box[to] <= edge + 1).length,
                    boxes.filter((box) => box[from] < edge - 1 && box[to] > edge + 1).length];
        };
        return [count("#tbody tr", "top", "bottom", bottom),
                count("#thead-row th", "left", "right", edges.right),
                note.hidden ? "" : note.innerText,
                note.scrollHeight - note.clientHeight,
                area.offsetWidth - area.clientWidth]; })()""")
    # 切れた行・切れた列・「ほか …」のはみ出し・スクロールバーの幅
    assert [cut_rows, cut_columns, *others] == [0, 0, 0, 0]
    rest = []
    if rows < all_rows:
        rest.append(f"{all_rows - rows} 行(全 {all_rows} 行)")
    if columns < all_columns:
        rest.append(f"{all_columns - columns} 列(全 {all_columns} 列)")
    assert text == ("ほか " + "、".join(rest) if rest else "")
    return rows, columns


@pytest.mark.parametrize(
    ("width", "height", "least"),
    [
        (1920, 1080, 4),
        (1080, 1920, 10),
        (768, 1024, 5),
        (800, 480, 2),
        (390, 844, 3),
        (844, 390, 1),
    ],
)
def test_wall_shows_whole_charts_and_rows_on_every_screen(
    board, tab, width, height, least
):
    """アラート 2 件と数字のカード 5 枚の下でも、グラフは切れず、表は least 行より少なくならない。"""
    kpi = {"title": "期限 14 日以内のロット", "query": "SELECT 1", "unit": "品目"}
    _save(
        board,
        alerts=[
            {
                "view": view,
                "column": column,
                "op": ">",
                "value": 0,
                "level": "warning",
                "message": "賞味期限まで 2 日以内のロットが残っています",
            }
            for view, column in (("hourly", "a"), ("stock", "column_1"))
        ],
        kpis={name: {**kpi, "target": 5} for name in ("soon", "late")},
        kiosk={"views": ["hourly", "stock"], "rotate_seconds": 60},
    )
    _screen(tab, width, height)
    tab.goto(_url(board, "/kiosk"))
    tab.wait_for(
        f'document.querySelectorAll(".alert-item").length === 2 && !!{CHART}'
        ' && document.querySelectorAll(".kpi-value").length === 5'
    )
    # カードが後から出ても、グラフは縮んで、下まで見える
    tab.wait_for("""(() => { const area = document.querySelector(".kiosk-main");
        const chart = area.querySelector(".active canvas").getBoundingClientRect();
        return chart.height > 60 && chart.bottom <= area.getBoundingClientRect().bottom
            && area.scrollHeight === area.clientHeight; })()""")
    assert tab.eval('document.getElementById("kiosk").scrollHeight - innerHeight') == 0
    _press_pill(tab, "在庫一覧")
    rows, columns = _wall_table(tab, 12, 12)
    assert rows >= least and columns > 1
    assert columns < 12 or width > 1080  # 幅の狭い画面では、入りきらない列がある
    _screen(tab, 3000, min(width, height))  # 広くなれば、隠した列が戻る
    tab.wait_for('!document.querySelector("#thead-row [hidden]")')
    assert _wall_table(tab, 12, 12)[1] == 12


def test_wall_counts_the_rows_again_when_the_room_changes(charts, tab):
    """アラートの行や数字のカードが後から出たり消えたりしても、数は合う。"""
    note = 'document.getElementById("kiosk-more")'
    _open_wall(tab, charts, 1920, 1080)
    _press_pill(tab, "long")
    header = 'document.querySelector(".kiosk-header").style.height'
    seen = [_wall_table(tab, 60, 2)[0]]
    for height in ("50vh", "calc(100vh - 160px)"):
        tab.eval(f'window.__text = {note}.innerText; {header} = "{height}"; 1')
        tab.wait_for(f"{note}.innerText !== window.__text")
        seen.append(_wall_table(tab, 60, 2)[0])
    first, half, none = seen
    assert first > half > none == 0
    _press_pill(tab, "empty_table")
    assert tab.eval(f"{note}.hidden")  # 「データがありません」の文は、行に数えない
    tab.eval(f'{header} = ""; 1')
    _press_pill(tab, "long")
    assert _wall_table(tab, 60, 2) == (first, 2)
    _press_pill(tab, "short")
    assert _wall_table(tab, 3, 2) == (3, 2)


def _wall_alerts(tab: Tab) -> tuple[int, str]:
    """大型表示に出ているアラートの行の数と、入りきらない件数の文。途中で切れて見える行は無い。"""
    rows, text, cut, over = tab.eval("""(() => {
        const banner = document.getElementById("alert-banner");
        const more = banner.querySelector(".alert-more");
        const bottom = banner.getBoundingClientRect().bottom + 1;
        const parts = [...banner.querySelectorAll(".alert-item, .alert-more")];
        return [banner.querySelectorAll(".alert-item").length,
                more ? more.innerText : "",
                parts.filter((el) => el.getBoundingClientRect().bottom > bottom).length,
                document.getElementById("kiosk").scrollHeight - innerHeight]; })()""")
    assert [cut, over] == [0, 0]
    return rows, text


@pytest.mark.parametrize(
    ("width", "height", "least"),
    [
        (1920, 1080, 4),
        (1080, 1920, 5),
        (1024, 600, 3),
        (800, 480, 2),
        (768, 1024, 3),
        (390, 844, 3),
        (844, 390, 1),
    ],
)
def test_wall_counts_the_alerts_that_do_not_fit(board, tab, width, height, least):
    """重大 6 件と注意 2 件。行は途中で切れず、残りは件数を書き、表も 1 行は見える。"""
    text = (
        "安全在庫を下回っている品目があります。今日のうちに発注の担当へ連絡してください"
    )
    _save(
        board,
        alerts=[
            {
                "view": "stock",
                "column": f"column_{i}",
                "op": ">",
                "value": 0,
                "level": "critical" if i <= 6 else "warning",
                "message": text,
            }
            for i in range(1, 9)
        ],
        kiosk={"views": ["stock"]},
    )
    _screen(tab, width, height)
    tab.goto(_url(board, "/kiosk"))
    tab.wait_for(
        'document.getElementById("alert-banner").innerText.includes("注意 2 件")'
        ' && document.querySelectorAll(".kpi-value").length === 3'
    )
    # 数字のカードが出ると、行の数を決め直す
    tab.eval("""(async () => {
        for (let i = 0; i < 5; i++) await new Promise(requestAnimationFrame);
        return 1; })()""")
    rows, rest = _wall_alerts(tab)
    assert least <= rows <= 5
    assert rest == f"ほか 重大 {6 - rows} 件、注意 2 件"
    colors = tab.eval("""[".alert-item", ".alert-more"].map((name) =>
        getComputedStyle(document.querySelector("#alert-banner " + name)).backgroundColor)""")
    assert colors[0] == colors[1]  # 隠れた重大が、目立たない色にならない
    assert _wall_table(tab, 12, 12)[0] >= 1

    # 場所が無くなれば 1 行まで減り、戻れば増える
    header = 'document.querySelector(".kiosk-header").style.height'
    count = 'document.querySelectorAll("#alert-banner .alert-item").length'
    room = tab.eval("""document.getElementById("alert-banner").offsetHeight
        + document.querySelector(".kiosk-main").offsetHeight
        - 2 * document.querySelector("#alert-banner .alert-item").offsetHeight""")
    tab.eval(f"""{header} = document.querySelector(".kiosk-header").offsetHeight
        + {room} + "px"; 1""")
    tab.wait_for(f"{count} === 1")
    assert _wall_alerts(tab) == (1, "ほか 重大 5 件、注意 2 件")
    tab.eval(f'{header} = ""; 1')
    tab.wait_for(f"{count} === {rows}")
    assert _wall_alerts(tab) == (rows, rest)


def _rules(view: str, *messages: str, level: str = "critical") -> list[dict]:
    """当てはまっているアラートのルール。文ごとに 1 件。"""
    rule = {"view": view, "column": "column_1", "op": ">", "level": level}
    return [{**rule, "value": i, "message": text} for i, text in enumerate(messages)]


def test_every_alert_takes_its_turn_when_the_wall_is_full(board, tab):
    """入りきらない重大の文も、番のたびに 1 件ずつ送るので、いつかは読める。"""
    texts = [
        f"{name}号機が止まりました。すぐに担当へ連絡してください" for name in "ABCDEF"
    ]
    kiosk = {"views": ["stock"], "rotate_seconds": 1}
    _save(board, alerts=_rules("stock", *texts), kiosk=kiosk)
    collect = """(() => {
        const texts = (name) => [...document.querySelectorAll("#alert-banner " + name)]
            .map((el) => el.innerText.split(" ")[0]);
        window.__read = new Set(); window.__first = [];
        setInterval(() => {
            texts(".alert-text").forEach((text) => window.__read.add(text));
            const first = texts(".alert-text")[0];
            if (first !== window.__first.at(-1)) window.__first.push(first);
        }, 50);
        return 1; })()"""
    _screen(tab, 800, 480)
    tab.goto(_url(board, "/kiosk"))
    tab.wait_for('document.querySelector("#alert-banner .alert-more") !== null')
    tab.eval(collect)
    tab.wait_for(f"window.__read.size === {len(texts)}", timeout=20)
    rows, rest = _wall_alerts(tab)
    assert rows < len(texts) and rest == f"ほか 重大 {len(texts) - rows} 件"

    # 全部が入る画面では、行は動かない
    _save(board, alerts=_rules("stock", *texts[:2]))
    _screen(tab, 1920, 1080)
    tab.goto(_url(board, "/kiosk"))
    tab.wait_for('document.querySelectorAll("#alert-banner .alert-item").length === 2')
    tab.eval(collect)
    tab.wait_for('document.getElementById("kiosk-progress-fill") !== null')
    time.sleep(3)  # 3 回分の番
    assert tab.eval("window.__first") == [texts[0]]


@pytest.mark.parametrize(
    ("width", "height", "shown"), [(800, 480, 5), (1024, 600, 12), (1920, 1080, 14)]
)
def test_many_number_cards_give_way_to_the_alerts(board, tab, width, height, shown):
    """カードが 14 枚あっても、重大の 1 行目と、残りの件数と、表の 1 行は見える。

    カードは足りない段の分だけ、下から隠す。
    """
    card = {
        "title": "安全在庫割れの品目",
        "query": "SELECT 3",
        "unit": "品目",
        "target": 5,
    }
    _save(
        board,
        alerts=_rules("stock", "停止 A", "停止 B"),
        kpis={f"k{i}": card for i in range(11)},
        kiosk={"views": ["stock"]},
    )
    _screen(tab, width, height)
    tab.goto(_url(board, "/kiosk"))
    tab.wait_for(
        'document.querySelectorAll(".kpi-value").length === 14'
        ' && document.querySelector("#alert-banner .alert-item") !== null'
    )
    tab.eval("""(async () => {
        for (let i = 0; i < 5; i++) await new Promise(requestAnimationFrame);
        return 1; })()""")
    rows, rest = _wall_alerts(tab)
    assert (rows, rest) in [(2, ""), (1, "ほか 重大 1 件")]
    assert _wall_table(tab, 12, 12)[0] >= 1
    whole, cut, note = tab.eval("""(() => {
        const bottom = document.getElementById("kpi-grid").getBoundingClientRect().bottom + 1;
        const boxes = [...document.querySelectorAll(".kpi-card")]
            .map((card) => card.getBoundingClientRect());
        return [boxes.filter((box) => box.bottom <= bottom && box.height > 40).length,
                boxes.filter((box) => box.top < bottom - 2 && box.bottom > bottom).length,
                document.querySelector(".kiosk-side").innerText]; })()""")
    assert (whole, cut) == (shown, 0)
    assert ("数字のカード ほか" in note) == (shown < 14)
    if shown < 14:
        assert f"数字のカード ほか {14 - shown} 枚" in note
        # 場所が戻れば、カードも戻る
        _screen(tab, 1920, 1080)
        tab.wait_for(
            '!document.querySelector(".kiosk-side").innerText.includes("数字のカード")'
        )
        assert tab.eval("""[...document.querySelectorAll(".kpi-card")]
            .every((card) => card.offsetHeight > 40)""")


def test_a_summed_up_line_on_the_wall_cannot_be_opened(board, tab):
    """画面をふいたときに開くと、表の場所が無くなったままになる。"""
    _save(
        board,
        alerts=_rules("stock", *"ABCDEFGH"),
        alert_display={"critical": "summary"},
        kiosk={"views": ["stock"]},
    )
    tab.goto(_url(board, "/kiosk"))
    tab.wait_for('document.querySelector("#alert-banner .alert-item") !== null')
    assert "ほか 7 件" in tab.eval('document.getElementById("alert-banner").innerText')
    assert tab.eval('document.querySelectorAll("#alert-banner details").length') == 0


def test_wall_shows_the_alerts_of_a_screen_it_cannot_read_first(board, tab):
    """新しいアラートも届かないときは、最後に届いたものを並べ直す。"""
    hourly = {**_rules("hourly", "出荷の遅れ", level="warning")[0], "column": "a"}
    _save(
        board,
        alerts=[hourly, *_rules("stock", "在庫の不足", level="warning")],
        kiosk={"views": ["hourly", "stock"], "rotate_seconds": 60},
    )
    first = 'document.querySelector("#alert-banner .alert-text").innerText'
    tab.send("Network.enable")
    tab.goto(_url(board, "/kiosk"))
    tab.wait_for('document.querySelectorAll("#alert-banner .alert-item").length === 2')
    assert "出荷の遅れ" in tab.eval(first)
    urls = ["*/api/views/stock*", "*/api/alerts*"]
    tab.send("Network.setBlockedURLs", {"urls": urls})
    _press_pill(tab, "在庫一覧")
    tab.wait_for(
        'document.querySelector(".kiosk-main").innerText.includes("取得できません")'
    )
    tab.wait_for(f'{first}.includes("在庫の不足")', timeout=5)


def test_wall_names_the_screen_that_cannot_be_read(charts, tab):
    """取得できないビューの番に、前のビューの表やグラフを残さない。"""
    main = 'document.querySelector(".kiosk-main").innerText.trim()'
    note = 'document.querySelector(".kiosk-side").innerText.includes("できません")'
    _open_wall(tab, charts, 1920, 1080)
    for before in ("long", "usage"):  # 表とグラフ
        _press_pill(tab, before)
        _press_pill(tab, "broken")
        assert tab.eval(main) == "データを取得できません"
        assert _texts(tab, ".view-pill.active") == ["broken"]
        assert not tab.eval(note)
    _press_pill(tab, "short")
    assert "データを取得できません" not in tab.eval(main)
    assert _wall_table(tab, 3, 2) == (3, 2)


def test_wall_says_when_only_the_numbers_are_old(board, tab):
    note = 'document.querySelector(".kiosk-side").innerText'
    text = "数字のカードを更新できません"
    tab.send("Network.enable")
    tab.goto(_url(board, "/kiosk"))
    tab.wait_for('document.querySelectorAll(".kpi-value").length === 3')
    assert text not in tab.eval(note)
    tab.send("Network.setBlockedURLs", {"urls": ["*/api/kpis"]})
    tab.wait_for(f"{note}.includes({json.dumps(text)})")
    assert "ok" in tab.eval('document.getElementById("status-light").className')
    tab.send("Network.setBlockedURLs", {"urls": []})
    tab.wait_for(f"!{note}.includes({json.dumps(text)})", timeout=20)


def test_wall_says_that_everything_is_old_when_the_server_is_gone(board, tab):
    """次の番に移っても、数字のカードだけが古いとは言わない。アラートも古い。"""
    _save(board, kiosk={"views": ["hourly", "stock"], "rotate_seconds": 2})
    note = 'document.querySelector(".kiosk-side").innerText'
    main = 'document.querySelector(".kiosk-main").innerText'
    tab.send("Network.enable")
    tab.goto(_url(board, "/kiosk"))
    tab.wait_for('document.querySelectorAll(".kpi-value").length === 3')
    tab.send("Network.setBlockedURLs", {"urls": ["*/api/*"]})
    for _ in range(2):  # 2 つの番
        tab.wait_for(f'{main}.includes("データを取得できません")', timeout=10)
        tab.wait_for(f'{note}.includes("データを更新できません")', timeout=5)
        assert "数字のカード" not in tab.eval(note)
        time.sleep(2)
    tab.send("Network.setBlockedURLs", {"urls": []})
    tab.wait_for(f'!{note}.includes("更新できません")', timeout=20)


@pytest.mark.parametrize(("width", "height"), [(390, 844), (360, 640), (320, 480)])
def test_a_wall_button_is_not_covered_by_the_next_row(board, tab, width, height):
    """下のボタンの、すき間まで広げた押せる場所が、上の段のボタンにかからない。"""
    _screen(tab, width, height)
    tab.goto(_url(board, "/kiosk"))
    rows, covered = tab.eval("""(() => {
        const pills = [...document.querySelectorAll(".view-pill")];
        const covered = pills.filter((pill) => {
            const box = pill.getBoundingClientRect();
            const at = (y) => document.elementFromPoint(box.left + box.width / 2, y);
            return at(box.top + 0.5) !== pill || at(box.bottom - 0.5) !== pill;
        });
        return [new Set(pills.map((pill) => pill.offsetTop)).size, covered.length]; })()""")
    assert rows > 1 and covered == 0


def test_wall_waits_for_someone_who_moves_the_table(charts, tab):
    """表を動かしている間は先頭へ戻さない。やめると、次の番で戻る(切り替えは 1 秒ごと)。"""
    top = 'document.querySelector(".kiosk-main").scrollTop'
    try:
        _save(charts, kiosk={"views": ["long"], "rotate_seconds": 1})
        _screen(tab, 1920, 1080)
        tab.goto(_url(charts, "/kiosk"))
        tab.wait_for('document.querySelectorAll("#tbody tr").length === 60')
        positions = []
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            tab.send(
                "Input.dispatchMouseEvent",
                {"type": "mouseWheel", "x": 900, "y": 600, "deltaX": 0, "deltaY": 60},
            )
            tab.cdp.pump(0.2)
            positions.append(tab.eval(top))
        assert positions == sorted(positions) and positions[-1] > 500, positions
        tab.wait_for(f"{top} === 0")
    finally:
        _reset_settings(charts)


def test_tooltip_has_the_full_date_and_only_the_values(charts, tab):
    """軸では短くした日付も、吹き出しには元のまま出る。上限は値として出さない。"""
    _open_chart(tab, charts, "/table/days")
    ticks = tab.eval(f"{CHART}.scales.x.ticks.map((tick) => tick.label)")
    assert ticks == ["12/19", "12/20", "12/21"]
    x, y = tab.eval("""(() => {
        const box = document.querySelector(".chart canvas").getBoundingClientRect();
        return [box.x + box.width / 2, box.y + box.height / 2]; })()""")
    tab.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    tab.wait_for(f"{CHART}.tooltip.opacity > 0")
    title, lines = tab.eval(
        f"[{CHART}.tooltip.title, {CHART}.tooltip.body.map((item) => item.lines)]"
    )
    assert title == [f"{date.today().year}-12-20"]
    assert lines == [["a: 90"]]


# ---------------------------------------------------------------------------
# ダッシュボードの並び(dashboard.columns / cards / kpis)
# ---------------------------------------------------------------------------
#: グラフのあるビュー 3 つ・無いビュー 2 つ・KPI 3 つ。dashboard には何も書いていない
BOARD_CONFIG = """
from monitor_app import (
    CellStyle, ChartDef, KpiCard, MonitorConfig, TableDef, Threshold, ViewDef
)

chart = ChartDef(type="bar", x="x", y="a")
few = "SELECT 'A' AS x, 1 AS a UNION ALL SELECT 'B', 2"
# 12 行 12 列。カードには収まらない
columns = ", ".join(f"n * {i} AS column_{i}" for i in range(1, 12))
stock = (
    "WITH RECURSIVE n(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM n WHERE n < 12) "
    f"SELECT '棚 ' || n AS shelf, {columns} FROM n"
)
red = Threshold(value=3, css_class="bg-danger text-white")
config = MonitorConfig(
    refresh_interval_ms=500,
    tables={"t": TableDef(columns={"id": "int"}, primary_key="id")},
    views={
        "hourly": ViewDef(title="時間帯別の出荷", query=few, chart=chart),
        "stock": ViewDef(
            title="在庫一覧", query=stock, styles={"column_1": CellStyle(greater_than=red)}
        ),
        "daily": ViewDef(title="日別の出荷", query=few, chart=chart),
        "moves": ViewDef(title="入出庫の記録", query="SELECT id FROM t"),
        "usage": ViewDef(title="棚列別の保管率", query=few, chart=chart),
    },
    kpis={
        "shipped": KpiCard(title="本日の出荷", query="SELECT 10"),
        "received": KpiCard(title="本日の入荷", query="SELECT 20"),
        "short": KpiCard(title="安全在庫割れ", query="SELECT 1"),
    },
)
"""


@pytest.fixture(scope="module")
def board_server(tmp_path_factory):
    project = tmp_path_factory.mktemp("board")
    (project / "config.py").write_text(BOARD_CONFIG, encoding="utf-8")
    env = helpers.child_env(MONITOR_ROOT_PATH=ROOT, MONITOR_ADMIN_KEY=ADMIN_KEY)
    with _running(project, env) as port:
        yield port


@pytest.fixture
def board(board_server):
    """BOARD_CONFIG のサーバー。テストが保存した並びは、終わったら消す。"""
    yield board_server
    _reset_settings(board_server)


def _screen(tab: Tab, width: int, height: int, *, mobile: bool = False) -> None:
    tab.send(
        "Emulation.setDeviceMetricsOverride",
        {
            "width": width,
            "height": height,
            "deviceScaleFactor": 1,
            "mobile": mobile,
        },
    )


def _texts(tab: Tab, selector: str) -> list[str]:
    return tab.eval(
        f"[...document.querySelectorAll({json.dumps(selector)})]"
        ".map((el) => el.textContent.trim())"
    )


def _cards_drawn(tab: Tab) -> None:
    """全部のカードにデータが届くのを待つ。"""
    tab.wait_for(
        '!!document.querySelector(".kpi-value, .dash-card")'
        ' && !document.querySelector(".kpi-card:not(:has(.kpi-value))")'
        ' && ![...document.querySelectorAll(".chart-message")]'
        '.some((message) => message.innerText === "読み込み中")'
    )


def _open_board(tab: Tab, port: int) -> None:
    tab.goto(_url(port, "/"))
    _cards_drawn(tab)


def test_board_without_a_layout_shows_all_charts_and_numbers_in_config_order(
    board, tab
):
    _open_board(tab, board)
    assert _texts(tab, ".kpi-title") == ["本日の出荷", "本日の入荷", "安全在庫割れ"]
    charts = ["時間帯別の出荷", "日別の出荷", "棚列別の保管率"]
    assert _texts(tab, ".dash-card-title") == charts
    assert tab.eval('document.querySelectorAll(".dash-card canvas").length') == 3
    widths = tab.eval("""[...document.querySelectorAll(".dash-card")]
        .map((card) => Math.round(card.getBoundingClientRect().width))""")
    assert len(set(widths)) == 1
    assert _texts(tab, ".view-list a") == ["在庫一覧", "入出庫の記録"]


#: カードの 1 段ごとの [ビューの名前, 列の数に直した幅]
SHELVES_JS = """((columns) => {
    const grid = document.getElementById("dashboard-grid").getBoundingClientRect();
    const shelves = new Map();
    document.querySelectorAll(".dash-card").forEach((card) => {
        const box = card.getBoundingClientRect();
        const name = card.querySelector("a").pathname.split("/").pop();
        const width = (box.width + 12) / ((grid.width + 12) / columns);
        const top = Math.round(box.top);
        if (!shelves.has(top)) shelves.set(top, []);
        shelves.get(top).push([name, Math.round(width * 100) / 100]);
    });
    return [...shelves.values()]; })"""
ONE_COLUMN = [[[name, 1]] for name in ("usage", "daily", "stock", "moves", "hourly")]


@pytest.mark.parametrize(
    ("columns", "width", "shelves"),
    [
        # moves は、1 段目の空きへ飛び越さない
        (
            3,
            1440,
            [
                [["usage", 1], ["daily", 1]],
                [["stock", 2], ["moves", 1]],
                [["hourly", 3]],
            ],
        ),
        (
            2,
            1440,
            [
                [["usage", 1], ["daily", 1]],
                [["stock", 2]],
                [["moves", 1]],
                [["hourly", 2]],
            ],
        ),
        (
            4,
            1440,
            [
                [["usage", 1], ["daily", 1], ["stock", 2]],
                [["moves", 1]],
                [["hourly", 4]],
            ],
        ),
        (1, 1440, ONE_COLUMN),
        (4, 899, ONE_COLUMN),  # 900px より狭ければ、列の数に関わらず 1 列
    ],
)
def test_cards_follow_the_order_and_width_of_the_layout(
    board, tab, columns, width, shelves
):
    cards = [
        {"view": "usage"},
        {"view": "daily"},
        {"view": "stock", "width": "wide"},
        {"view": "moves"},
        {"view": "hourly", "width": "full"},
    ]
    _save(board, dashboard={"columns": columns, "cards": cards})
    _screen(tab, width, 900)
    _open_board(tab, board)
    shown = 1 if width < 900 else columns
    assert tab.eval(f"{SHELVES_JS}({shown})") == shelves
    assert tab.errors() == []


def test_board_shows_only_the_numbers_of_the_layout(board, tab):
    kpis = [{"kpi": "short"}, {"kpi": "received", "hidden": True}]
    _save(board, dashboard={"kpis": kpis})
    _open_board(tab, board)
    assert _texts(tab, ".kpi-title") == ["安全在庫割れ", "本日の出荷"]


#: 表の行。セルごとの [文字, 背景の色]
CELLS_JS = """[...document.querySelectorAll("table.data tbody tr")].map((row) =>
    [...row.cells].map((cell) =>
        [cell.innerText, getComputedStyle(cell).backgroundColor]))"""


def test_table_card_shows_the_first_rows_of_the_table_page(board, tab):
    cards = [{"view": "usage"}, {"view": "stock", "width": "full"}]
    _save(board, dashboard={"columns": 1, "cards": cards})
    tab.goto(_url(board, "/table/stock"))
    tab.wait_for('document.querySelectorAll("#tbody tr").length === 12')
    everything = tab.eval(CELLS_JS)
    assert len({color for row in everything for _, color in row}) == 2  # 赤いセルがある

    _open_board(tab, board)
    rows = tab.eval(CELLS_JS)
    assert 5 <= len(rows) < 12
    assert rows == everything[: len(rows)]
    chart, table = tab.eval("""["usage", "stock"].map((name) => document
        .querySelector(`.dash-card:has([href$="/${name}"])`).offsetHeight)""")
    assert table == pytest.approx(chart, abs=2)
    link = """(() => { const link = document.querySelector(".dash-card-all");
        return [link.innerText, link.getAttribute("href")]; })()"""
    assert tab.eval(link) == ["すべて見る", ROOT + "/table/stock"]
    # 残りの行は、サーバーからも送られてこない
    [sent] = {
        r["request"]["url"].partition(ROOT)[2]
        for r in tab.network("Network.requestWillBeSent")
        if "/views/batch" in r["request"]["url"]
    }
    views = json.loads(_request(board, "GET", ROOT + sent)[1])["views"]
    assert len(views["stock"]["data"]) < 12
    assert tab.errors() == []


def test_table_wider_than_its_card_scrolls_inside_the_card(board, tab):
    _save(board, dashboard={"cards": [{"view": "stock"}]})
    _screen(tab, 390, 844, mobile=True)
    _open_board(tab, board)
    page, inside = tab.eval("""(() => {
        const table = document.querySelector(".dash-table");
        table.scrollLeft = 99999;
        const card = table.closest(".dash-card").getBoundingClientRect();
        const last = table.querySelector("th:last-child").getBoundingClientRect();
        return [document.documentElement.scrollWidth, last.right < card.right]; })()""")
    assert page == 390
    assert inside is True  # 最後の列まで動かして見られる


def test_table_cards_are_readable_in_both_themes(board, tab):
    _save(board, dashboard={"cards": [{"view": "stock"}, {"view": "moves"}]})
    _open_board(tab, board)
    assert "すべて見る" in _texts(tab, ".dash-card a")
    for theme in ("light", "dark"):
        tab.eval(f'document.documentElement.setAttribute("data-theme", "{theme}")')
        result = tab.eval(CONTRAST_JS)
        assert result["theme"] == theme
        assert result["failing"] == [], result["failing"]


# ---------------------------------------------------------------------------
# ダッシュボードの並びの編集(/?edit=1)
# ---------------------------------------------------------------------------
#: BOARD_CONFIG のまま(何も保存していないとき)に出るカード
CHARTS = ["時間帯別の出荷", "日別の出荷", "棚列別の保管率"]
NUMBERS = ["本日の出荷", "本日の入荷", "安全在庫割れ"]


class Pointer:
    """マウス(touch=True なら指)。ページには、本物の入力として届く。"""

    def __init__(self, tab: Tab, *, touch: bool = False) -> None:
        self.tab = tab
        self.touch = touch
        self.at = (0.0, 0.0)

    def _send(self, kind: str) -> None:
        x, y = self.at
        if self.touch:
            points = [] if kind in ("End", "Cancel") else [{"x": x, "y": y}]
            params = {"type": f"touch{kind}", "touchPoints": points}
            self.tab.send("Input.dispatchTouchEvent", params)
            return
        names = {"Start": "mousePressed", "Move": "mouseMoved", "End": "mouseReleased"}
        params = {"type": names[kind], "x": x, "y": y, "button": "left"}
        params |= {"buttons": int(kind != "End"), "clickCount": 1}
        self.tab.send("Input.dispatchMouseEvent", params)

    def press(self, x: float, y: float) -> None:
        self.at = (x, y)
        self._send("Start")

    def move(self, x: float, y: float) -> None:
        from_x, from_y = self.at
        for step in (0.25, 0.5, 0.75, 1):
            self.at = (from_x + (x - from_x) * step, from_y + (y - from_y) * step)
            self._send("Move")

    def release(self) -> None:
        self._send("End")

    def cancel(self) -> None:
        """指の操作が、着信などで途切れる。"""
        self._send("Cancel")


def _open_editor(tab: Tab, port: int) -> None:
    """ログインして編集の画面を開く。"""
    _login_as_admin(tab, port, "/?edit=1")
    _cards_drawn(tab)


#: 並んでいるカードの名前。つかんでいるカードは除き、それが入る場所は「枠」
ORDER_JS = """((grid) => [...document.querySelectorAll(grid + " > :not(.lifted)")]
    .map((el) => el.getAttribute("aria-label") ?? "枠"))"""


def _order(tab: Tab, grid: str = "#edit-cards") -> list[str]:
    return tab.eval(f"{ORDER_JS}('{grid}')")


def _grip(tab: Tab, name: str, at: float = 0.5) -> tuple[float, float]:
    """カードのつまみの真ん中。画面の上から at(0〜1)の高さに来るように、ページを送る。"""
    x, y = tab.eval(f"""(() => {{
        const grip = document.querySelector('.edit-item[aria-label="{name}"] .edit-grip');
        const top = grip.getBoundingClientRect().top - innerHeight * {at};
        scrollBy({{ top, behavior: "instant" }});
        const box = grip.getBoundingClientRect();
        return [box.x + box.width / 2, box.y + box.height / 2]; }})()""")
    return x, y


def _corner(tab: Tab, name: str) -> tuple[float, float]:
    """カードの左上。"""
    x, y = tab.eval(f"""(() => {{
        const item = document.querySelector('.edit-item[aria-label="{name}"]');
        const box = item.getBoundingClientRect(); return [box.x, box.y]; }})()""")
    return x, y


def _live(tab: Tab) -> str:
    """読み上げる文。"""
    return tab.eval('document.getElementById("edit-live").textContent')


def _status(tab: Tab) -> str:
    """下の帯の文。"""
    return tab.eval('document.getElementById("edit-status").innerText')


#: 押すもの → [入っているカードの名前(カードの外なら ""), 名前]
CALLED_JS = """((el) => [el.closest(".edit-item")?.getAttribute("aria-label") ?? "",
    el.getAttribute("aria-label") ?? el.innerText.trim().replace(/\\s+/g, " ")])"""


def _focus(tab: Tab) -> list[str]:
    """フォーカスのあるもの([カードの名前, 押すものの名前])。"""
    return tab.eval(f"{CALLED_JS}(document.activeElement)")


def _press_key_on(tab: Tab, name: str, card: str = "") -> None:
    """Tab キーだけで card の中の name まで進み、Enter を押す。"""
    for _ in range(100):
        if _focus(tab) == [card, name]:
            _key(tab, "Enter")
            return
        _key(tab, "Tab")
    raise AssertionError(f"Tab キーで {card or '画面'} の「{name}」に届きません")


def _click(tab: Tab, name: str, card: str = "") -> None:
    """card の中の name を押す。card が無ければ、カードの外のもの。"""
    wanted = json.dumps([card, name], ensure_ascii=False)
    tab.eval(f"""[...document.querySelectorAll("main button, main a")]
        .find((el) => {CALLED_JS}(el).join() === {wanted}.join()).click(); 1""")


def _dashboard(port: int) -> dict:
    return _settings(port)["settings"]["dashboard"]


def _wait_for_board(tab: Tab) -> None:
    """保存して、いつものダッシュボードに移るのを待つ。"""
    tab.wait_for(f'location.pathname + location.search === "{ROOT}/"')
    tab.wait_for("document.readyState === 'complete'")
    _cards_drawn(tab)


@pytest.mark.parametrize("touch", [False, True], ids=["mouse", "touch"])
@pytest.mark.parametrize(
    ("grid", "name", "onto", "order"),
    [
        ("#edit-cards", CHARTS[2], CHARTS[1], [CHARTS[0], CHARTS[2], CHARTS[1]]),
        ("#edit-cards", CHARTS[0], CHARTS[1], [CHARTS[1], CHARTS[0], CHARTS[2]]),
        ("#edit-kpis", NUMBERS[2], NUMBERS[0], [NUMBERS[2], *NUMBERS[:2]]),
    ],
    ids=["forward", "back", "number"],
)
def test_card_moves_by_its_grip(board, tab, touch, grid, name, onto, order):
    """マウスでも指でも、つかんで動かせる。途中でほかのカードが場所を空ける。"""
    _screen(tab, *((390, 844) if touch else (1440, 900)), mobile=touch)
    _open_editor(tab, board)
    # 動かしても、描いたグラフはそのまま残る
    canvases = "[...document.querySelectorAll('canvas')]"
    tab.eval(f"{canvases}.forEach((canvas) => (canvas.kept = true)); 1")

    pointer = Pointer(tab, touch=touch)
    going_up = order.index(name) < _order(tab, grid).index(name)
    x, y = _grip(tab, name, at=0.7 if going_up else 0.2)
    from_x, from_y = _corner(tab, name)
    to_x, to_y = _corner(tab, onto)
    dx, dy = (to_x - from_x) * 0.8, (to_y - from_y) * 0.8  # ぴったり合わせなくてよい
    pointer.press(x, y)
    tab.cdp.pump(0.8)  # 指を置いたまま、少し待ってから動かす人もいる
    pointer.move(x + dx, y + dy)
    held = ["枠" if card == name else card for card in order]
    tab.wait_for(f"{json.dumps(held)}.join() === {ORDER_JS}('{grid}').join()")
    tab.wait_for(f"""(() => {{
        const box = document.querySelector(".lifted").getBoundingClientRect();
        const off = [box.x - {from_x + dx}, box.y - {from_y + dy}];
        return Math.hypot(...off) < 5; }})()""")

    pointer.release()
    assert _order(tab, grid) == order
    assert _live(tab) == f"「{name}」を {order.index(name) + 1} 番目に動かしました"
    assert _status(tab) == "保存していない変更があります"
    drawn = f"""{canvases}.map((canvas) => canvas.kept && canvas.getContext("2d")
        .getImageData(0, 0, canvas.width, canvas.height).data.some((v) => v))"""
    assert tab.eval(drawn) == [True] * 3
    assert tab.errors() == []


def test_wide_card_takes_a_row_of_its_own_without_a_gap_before_it(board, tab):
    """横いっぱいのカードは、1 つ前の番号に置いても同じ場所になる。その前の段に空きを作らない。"""
    full = {"view": "stock", "width": "full"}
    views = [{"view": view} for view in ("hourly", "daily", "usage")]
    _save(board, dashboard={"columns": 2, "cards": [*views, full]})
    _screen(tab, 1440, 1400)
    _open_editor(tab, board)
    pointer = Pointer(tab)
    x, y = _grip(tab, "在庫一覧")
    up = _corner(tab, CHARTS[2])[1] - _corner(tab, "在庫一覧")[1]
    pointer.press(x, y)
    pointer.move(x, y + up)
    held = [CHARTS[0], CHARTS[1], "枠", CHARTS[2]]
    tab.wait_for(f"{ORDER_JS}('#edit-cards').join() === '{','.join(held)}'")


def test_held_card_follows_only_the_finger_that_took_it(board, tab):
    """つまみに 2 本の指が触れて、後から触れた指だけが下へ動く。"""
    _screen(tab, 390, 844, mobile=True)
    _open_editor(tab, board)
    x, y = _grip(tab, CHARTS[0], at=0.2)
    for kind, down in (("touchStart", []), ("touchStart", [0]), ("touchMove", [400])):
        points = [{"x": x, "y": y + dy, "id": i} for i, dy in enumerate([0, *down])]
        tab.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
    tab.cdp.pump(0.3)
    assert _order(tab) == ["枠", *CHARTS[1:]]
    tab.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    tab.wait_for(f"{ORDER_JS}('#edit-cards').join() === '{','.join(CHARTS)}'")
    assert _status(tab) == "変更はありません"


@pytest.mark.parametrize(
    ("width", "height", "touch"),
    [(1440, 2000, False), (390, 844, True)],
    ids=["mouse", "touch"],
)
def test_place_of_a_held_card_does_not_jump_back_and_forth(
    board, tab, width, height, touch
):
    """幅の違うカードの間でも、指を止めている間は、入る場所もページも動かない。"""
    cards = [
        {"view": "usage"},
        {"view": "stock", "width": "wide"},
        {"view": "daily"},
        {"view": "hourly", "width": "full"},
        {"view": "moves"},
    ]
    _save(board, dashboard={"cards": cards})
    _screen(tab, width, height, mobile=touch)
    _open_editor(tab, board)
    pointer = Pointer(tab, touch=touch)
    pointer.press(*_grip(tab, "日別の出荷"))
    tab.eval("""(() => {
        const grid = document.getElementById("edit-cards");
        window.moved = 0;
        new MutationObserver(() => (moved += 1)).observe(grid, { childList: true });
        addEventListener("scroll", () => (moved += 1));
        return 1; })()""")
    places = set()
    for right in (0.25, 0.6):
        for down in (0.2, 0.35, 0.5, 0.65, 0.75):
            pointer.move(width * right, height * down)
            tab.cdp.pump(0.15)
            tab.eval("moved = 0; 1")
            tab.cdp.pump(0.15)
            assert tab.eval("moved") == 0, (right, down)
            places.add(_order(tab).index("枠"))
    assert len(places) >= 2


def test_page_and_other_cards_stay_as_they_are_when_a_row_gets_empty(board, tab):
    """いちばん下まで送ったページは、段が 1 つ減ると、縮んだ分だけ跳ねる。"""
    cards = [
        {"view": "usage"},
        {"view": "stock", "width": "full"},
        {"view": "daily"},
        {"view": "hourly", "hidden": True},
    ]
    _save(board, dashboard={"columns": 2, "cards": cards})
    _screen(tab, 1440, 1200)
    _open_editor(tab, board)
    pointer = Pointer(tab)
    pointer.press(*_grip(tab, "日別の出荷", at=0))
    shape = """[scrollY, ...[...document.querySelectorAll("#edit-cards .edit-item")]
        .map((item) => item.offsetHeight)]"""
    before = tab.eval(shape)
    pointer.move(1200, 200)  # 「棚列別の保管率」の右の空きへ
    tab.wait_for(f"{ORDER_JS}('#edit-cards').indexOf('枠') === 1")
    tab.cdp.pump(0.3)
    assert tab.eval(shape) == before


def test_pressing_the_grip_alone_changes_nothing(board, tab):
    """横いっぱいのカードは、置く番号が違っても同じ場所になることがある。"""
    cards = [{"view": "usage"}, {"view": "stock", "width": "full"}, {"view": "daily"}]
    _save(board, dashboard={"cards": cards})
    _screen(tab, 1440, 900)
    _open_editor(tab, board)
    order = _order(tab)
    pointer = Pointer(tab)
    for name in order:
        pointer.press(*_grip(tab, name))
        tab.wait_for('!!document.querySelector(".edit-slot")')
        pointer.release()
    assert _order(tab) == order
    assert _status(tab) == "変更はありません"


@pytest.mark.parametrize("touch", [False, True], ids=["mouse", "touch"])
def test_page_scrolls_while_a_card_is_held_near_the_edge(board, tab, touch):
    _save(board, dashboard={"columns": 1})
    width, height = (390, 844) if touch else (1440, 700)
    _screen(tab, width, height, mobile=touch)
    _open_editor(tab, board)
    first, second, third = CHARTS
    pointer = Pointer(tab, touch=touch)
    for edge, held in (
        (height - 20, [second, third, "枠"]),
        (20, ["枠", second, third]),
    ):
        x, y = _grip(tab, first, at=0.4)
        pointer.press(x, y)
        pointer.move(x, edge)
        tab.wait_for(f"{ORDER_JS}('#edit-cards').join() === '{','.join(held)}'")
        pointer.release()
        assert _order(tab) == [first if card == "枠" else card for card in held]
    assert _status(tab) == "変更はありません"  # 元の並びに戻った


@pytest.mark.parametrize("touch", [False, True], ids=["escape", "cancelled-touch"])
def test_held_card_can_be_put_back(board, tab, touch):
    _screen(tab, *((390, 844) if touch else (1440, 900)), mobile=touch)
    _open_editor(tab, board)
    pointer = Pointer(tab, touch=touch)
    x, y = _grip(tab, CHARTS[0], at=0.2)
    (from_x, from_y), (to_x, to_y) = (_corner(tab, name) for name in CHARTS[:2])
    pointer.press(x, y)
    pointer.move(x + to_x - from_x, y + to_y - from_y)
    tab.wait_for(f"{ORDER_JS}('#edit-cards').indexOf('枠') > 0")
    if touch:
        pointer.cancel()  # Chrome の返事は、ページが受け取るより先に来ることがある
    else:
        _key(tab, "Escape")
        pointer.release()
    tab.wait_for(f"{ORDER_JS}('#edit-cards').join() === '{','.join(CHARTS)}'")
    assert _live(tab) == "元の場所に戻しました"
    assert _status(tab) == "変更はありません"


def test_everything_can_be_done_with_the_keyboard_alone(board, tab):
    """ダッシュボードから編集を開き、並べ替え・幅・見せ方・隠す・足す・列の数・保存まで。"""
    _screen(tab, 1440, 900)
    _open_editor(tab, board)
    _open_board(tab, board)
    _press_key_on(tab, "レイアウトを編集")
    tab.wait_for("location.search === '?edit=1' && document.readyState === 'complete'")
    _cards_drawn(tab)
    hourly, daily, usage = CHARTS

    _press_key_on(tab, "前へ", usage)
    assert _order(tab) == [hourly, usage, daily]
    assert _live(tab) == f"「{usage}」を 2 番目に動かしました"
    for _ in range(2):  # フォーカスは同じボタンに残り、続けて押せる。端では何も起きない
        assert _focus(tab) == [usage, "前へ"]
        _key(tab, "Enter")
        assert _order(tab) == [usage, hourly, daily]
    assert tab.eval('document.activeElement.getAttribute("aria-disabled")') == "true"

    _press_key_on(tab, "横いっぱい", usage)
    _press_key_on(tab, "表", hourly)
    # 場所の変わらないカードからは、フォーカスが外れない(読み上げがボタンの名前を繰り返さない)
    tab.eval(
        "window.focused = 0; addEventListener('focus', () => (focused += 1), true)"
    )
    _key(tab, "Enter")
    assert (_focus(tab), tab.eval("focused")) == ([hourly, "表"], 0)
    _press_key_on(tab, "隠す", daily)
    assert _focus(tab) == [hourly, "隠す"]
    _press_key_on(tab, "在庫一覧 表")
    assert _focus(tab) == ["在庫一覧", "在庫一覧"]
    _press_key_on(tab, "2")
    _press_key_on(tab, "前へ", "安全在庫割れ")
    assert _order(tab, "#edit-kpis") == [NUMBERS[0], NUMBERS[2], NUMBERS[1]]
    _press_key_on(tab, "保存")

    _wait_for_board(tab)
    assert tab.eval(f"{SHELVES_JS}(2)") == [
        [["usage", 2]],
        [["hourly", 1], ["stock", 1]],
    ]
    assert tab.eval(CARDS_JS) == {usage: "グラフ", hourly: "表", "在庫一覧": "表"}
    assert _texts(tab, ".kpi-title") == [NUMBERS[0], NUMBERS[2], NUMBERS[1]]
    plain = {"hidden": False, "as_table": False, "width": "normal"}
    assert _dashboard(board) == {
        "views": [],
        "columns": 2,
        # 何も書かなければ出るカードだけは、隠すことも書く(入出庫の記録は書かない)
        "cards": [
            {"view": "usage", **plain, "width": "full"},
            {"view": "hourly", **plain, "as_table": True},
            {"view": "stock", **plain},
            {"view": "daily", **plain, "hidden": True},
        ],
        "kpis": [
            {"kpi": name, "hidden": False} for name in ("shipped", "short", "received")
        ],
    }
    assert tab.errors() == []


#: フォーカスのあるものが、ヘッダーにも下の帯にも隠れずに見えているか
FOCUS_IN_VIEW_JS = """(() => {
    const box = document.activeElement.getBoundingClientRect();
    const header = document.querySelector(".site-header").getBoundingClientRect();
    const bar = document.getElementById("edit-bar").getBoundingClientRect();
    return box.top >= header.bottom && box.bottom <= bar.top; })()"""


def test_card_moved_by_its_button_stays_in_view(board, tab):
    _save(board, dashboard={"columns": 1})
    _screen(tab, 1440, 700)
    _open_editor(tab, board)
    _press_key_on(tab, "後ろへ", CHARTS[0])
    tab.wait_for(FOCUS_IN_VIEW_JS)
    _key(tab, "Enter")
    assert _order(tab) == [CHARTS[1], CHARTS[2], CHARTS[0]]
    assert _focus(tab) == [CHARTS[0], "後ろへ"]
    tab.wait_for(FOCUS_IN_VIEW_JS)


@pytest.mark.parametrize(
    ("grid", "name", "chip", "neighbour"),
    [
        ("#edit-cards", "日別の出荷", "日別の出荷 グラフ", "棚列別の保管率"),
        ("#edit-kpis", "安全在庫割れ", "安全在庫割れ 数字", "本日の入荷"),
    ],
)
def test_hidden_card_waits_below_and_comes_back_at_the_end(
    board, tab, grid, name, chip, neighbour
):
    _save(board, dashboard={"columns": 1})
    _screen(tab, 1440, 900)
    _open_editor(tab, board)
    others = [card for card in _order(tab, grid) if card != name]
    _click(tab, "隠す", name)
    assert _order(tab, grid) == others
    assert _live(tab) == f"「{name}」を隠しました。「出していないカード」から戻せます"
    assert _focus(tab) == [neighbour, "隠す"]

    _click(tab, chip)
    assert _order(tab, grid) == [*others, name]
    assert _live(tab) == f"「{name}」を最後に加えました"
    assert _focus(tab) == [name, name]
    tab.wait_for(FOCUS_IN_VIEW_JS)
    _cards_drawn(tab)
    assert tab.eval(
        "document.activeElement.querySelector('canvas, .kpi-value') !== null"
    )


def test_every_card_can_be_hidden_and_brought_back(board, tab):
    _screen(tab, 1440, 900)
    _open_editor(tab, board)
    for name in [*NUMBERS, *CHARTS]:
        _click(tab, "隠す", name)
    assert _order(tab) == _order(tab, "#edit-kpis") == []
    assert _focus(tab) == ["", "本日の出荷 数字"]
    _click(tab, "保存")
    tab.wait_for(f'location.pathname + location.search === "{ROOT}/"')
    tab.wait_for("document.readyState === 'complete'")
    assert _texts(tab, "main .empty") == [
        "このダッシュボードのカードは、すべて隠してあります。"
        "「レイアウトを編集」から戻せます。"
    ]

    _click(tab, "レイアウトを編集")
    tab.wait_for("location.search === '?edit=1' && document.readyState === 'complete'")
    _click(tab, "棚列別の保管率 グラフ")
    _click(tab, "保存")
    _wait_for_board(tab)
    assert _texts(tab, ".dash-card-title") == ["棚列別の保管率"]
    assert tab.errors() == []


def test_card_shows_its_data_as_a_chart_and_as_a_table(board, tab):
    _screen(tab, 1440, 900)
    _open_editor(tab, board)
    name = "日別の出荷"
    card = f"""document.querySelector('[aria-label="{name}"] .edit-body')"""
    drawn = f"""{card}.querySelector("canvas")?.getContext("2d")
        .getImageData(0, 0, 400, 200).data.some((value) => value)"""
    for _ in range(2):
        _click(tab, "表", name)
        tab.wait_for(f"{card}.querySelectorAll('tbody tr').length === 2")
        assert tab.eval(f"!{card}.querySelector('canvas')")
        _click(tab, "グラフ", name)
        tab.wait_for(drawn)
        assert tab.eval(f"!{card}.querySelector('table')")
    assert _status(tab) == "変更はありません"
    assert tab.errors() == []


def test_only_widths_that_look_different_are_offered(board, tab):
    _save(board, dashboard={"cards": [{"view": "usage", "width": "wide"}]})
    _screen(tab, 1440, 900)
    _open_editor(tab, board)
    offered = """[...document.querySelectorAll(
        '[aria-label="棚列別の保管率"] [aria-label="幅"] button')]
        .filter((el) => el.checkVisibility())
        .map((el) => (el.ariaPressed === "true" ? "✓" : "") + el.innerText)"""
    grid = "getComputedStyle(document.getElementById('edit-cards'))"
    shelves = f"{grid}.gridTemplateColumns.split(' ')"
    for columns, widths in (
        ("4", ["標準", "✓広い", "横いっぱい"]),
        ("3", ["標準", "✓広い", "横いっぱい"]),
        ("2", ["標準", "✓横いっぱい"]),
        ("1", []),
    ):
        _click(tab, columns)
        assert tab.eval(offered) == widths
        assert tab.eval(f"{shelves}.length") == int(columns)


def test_saved_layout_reaches_a_dashboard_that_is_already_open(board, tab, other_tab):
    _open_board(other_tab, board)
    _open_editor(tab, board)
    _click(tab, "前へ", "棚列別の保管率")
    _click(tab, "隠す", "本日の出荷")
    _click(tab, "保存")
    _wait_for_board(tab)
    saved = [
        "本日の入荷",
        "安全在庫割れ",
        "時間帯別の出荷",
        "棚列別の保管率",
        "日別の出荷",
    ]
    titles = ".kpi-title, .dash-card-title"
    assert _texts(tab, titles) == saved
    other_tab.wait_for(f"""[...document.querySelectorAll("{titles}")]
        .map((el) => el.textContent).join() === "{",".join(saved)}" """)


def test_first_layout_comes_back_and_nothing_stays_saved(board, tab):
    cards = [{"view": "stock"}, {"view": "daily", "hidden": True}]
    kpis = [{"kpi": "short"}, {"kpi": "shipped", "hidden": True}]
    _save(board, dashboard={"columns": 1, "cards": cards, "kpis": kpis})
    _open_editor(tab, board)
    assert _order(tab) == ["在庫一覧", "時間帯別の出荷", "棚列別の保管率"]
    _click(tab, "最初の配置に戻す")
    assert _order(tab) == CHARTS
    assert _order(tab, "#edit-kpis") == NUMBERS
    assert _status(tab) == "保存していない変更があります"
    assert _dashboard(board)["columns"] == 1  # 保存するまでは変わらない
    _click(tab, "保存")
    _wait_for_board(tab)
    assert _texts(tab, ".dash-card-title") == CHARTS
    assert _settings(board)["customized"] is False


def test_first_layout_is_the_one_that_config_py_has_now(tmp_path, tab):
    """開いたままの画面から保存しても、書き換える前の config.py の並びを残さない。"""
    config = tmp_path / "config.py"
    first = """
from monitor_app import DashboardConfig
config = config.model_copy(update={
    "dashboard": DashboardConfig(views=["hourly", "daily"], columns=%d)
})
"""
    config.write_text(BOARD_CONFIG + first % 3, encoding="utf-8")
    # 同じ秒のうちに同じ長さで書き換えると、Python は前の .pyc を使う。それを作らせない
    env = helpers.child_env(
        MONITOR_ROOT_PATH=ROOT, MONITOR_ADMIN_KEY=ADMIN_KEY, PYTHONDONTWRITEBYTECODE="1"
    )
    with _running(tmp_path, env) as port:
        _save(port, dashboard={"columns": 1})
        _open_editor(tab, port)
    config.write_text(BOARD_CONFIG + first % 2, encoding="utf-8")
    with _running(tmp_path, env, port=port):
        _click(tab, "最初の配置に戻す")
        _click(tab, "保存")
        _wait_for_board(tab)
        assert _dashboard(port)["columns"] == 2
        assert _settings(port)["customized"] is False

        # config.py にあるビューを設定ページで消してあっても、保存できる
        _save(
            port,
            views={"hourly": None},
            dashboard={"views": ["daily"], "columns": 1},
        )
        tab.goto(_url(port, "/?edit=1"))
        _click(tab, "最初の配置に戻す")
        _click(tab, "保存")
        _wait_for_board(tab)
        assert _texts(tab, ".dash-card-title") == ["日別の出荷"]
        assert _dashboard(port)["columns"] == 2


def _dialog(tab: Tab, action: str, *, accept: bool) -> dict:
    """action(JS)で開いた確認の窓に答え、その種類と文を返す。"""
    opened = "Page.javascriptDialogOpening"
    before = len(tab.network(opened))
    tab.eval(f"setTimeout(() => {{ {action} }}, 0); 1")
    deadline = time.monotonic() + 8
    while len(tab.network(opened)) == before:
        assert time.monotonic() < deadline, f"確認の窓が開きません: {action}"
        tab.cdp.pump(0.05)
    tab.send("Page.handleJavaScriptDialog", {"accept": accept})
    return tab.network(opened)[-1]


def test_quitting_keeps_the_old_layout_and_asks_only_about_changes(board, tab):
    quit_page = 'document.getElementById("edit-quit").click()'
    _open_editor(tab, board)
    _press_key_on(tab, "後ろへ", CHARTS[0])
    moved = [CHARTS[1], CHARTS[0], CHARTS[2]]
    asked = _dialog(tab, quit_page, accept=False)
    question = "保存していない変更があります。保存しないで終わりますか?"
    assert (asked["type"], asked["message"]) == ("confirm", question)
    # ブラウザで読み直す・閉じるときも、ブラウザが聞く
    assert _dialog(tab, "location.reload()", accept=False)["type"] == "beforeunload"
    assert _order(tab) == moved

    asked = len(tab.network("Page.javascriptDialogOpening"))
    _dialog(tab, quit_page, accept=True)
    _wait_for_board(tab)
    assert _texts(tab, ".dash-card-title") == CHARTS
    assert _settings(board)["customized"] is False
    tab.goto(_url(board, "/?edit=1"))
    tab.eval(quit_page)
    _wait_for_board(tab)
    assert len(tab.network("Page.javascriptDialogOpening")) == asked + 1


def _patches(tab: Tab) -> list[int]:
    """設定を保存する要求への、応答の状態コード。"""
    sent = {
        r["requestId"]
        for r in tab.network("Network.requestWillBeSent")
        if r["request"]["method"] == "PATCH"
    }
    received = tab.network("Network.responseReceived")
    return [r["response"]["status"] for r in received if r["requestId"] in sent]


#: ほかの人が保存したことに、編集の画面が先に気づくか、保存を断られて(409)初めて気づくか
noticed = pytest.mark.parametrize("noticed", [True, False], ids=["noticed", "refused"])


@noticed
def test_someone_elses_change_of_other_settings_does_not_disturb(board, tab, noticed):
    """編集の途中で読み直さない。並びを変えたのでなければ、聞かずに保存する。"""
    _open_editor(tab, board)
    _click(tab, "前へ", "棚列別の保管率")
    mine = _order(tab)
    tab.eval("window.same_page = true")
    if not noticed:
        tab.eval("MonitorCore.holdReload(() => {}); 1")
    _save(board, app_title="別の名前")
    tab.cdp.pump(2)
    assert tab.eval("window.same_page") is True
    assert _order(tab) == mine
    assert _status(tab) == "保存していない変更があります"
    _click(tab, "保存")
    _wait_for_board(tab)
    assert _texts(tab, ".dash-card-title") == mine
    assert _settings(board)["settings"]["app_title"] == "別の名前"
    assert _patches(tab) == ([200] if noticed else [409, 200])


@noticed
def test_someone_elses_layout_is_not_overwritten(board, tab, noticed):
    _open_editor(tab, board)
    _click(tab, "前へ", "棚列別の保管率")
    mine = _order(tab)
    if not noticed:
        tab.eval("MonitorCore.holdReload(() => {}); 1")
    _save(board, dashboard={"columns": 2, "cards": [{"view": "stock"}]})
    theirs = _dashboard(board)
    if not noticed:
        _click(tab, "保存")
    tab.wait_for("""document.getElementById("edit-status").innerText
        .includes("ほかの人が、先にダッシュボードの設定を変えました")""")
    assert _order(tab) == mine  # 変更は画面に残る
    _click(tab, "保存")  # もう一度押しても、上書きしない
    tab.cdp.pump(1)
    assert _dashboard(board) == theirs
    assert 200 not in _patches(tab)
    _click(tab, "読み込み直す(今の変更は捨てる)")
    tab.wait_for(f"{ORDER_JS}('#edit-cards')[0] === '在庫一覧'")
    assert _status(tab) == "変更はありません"


def test_untouched_editor_moves_on_to_someone_elses_layout(board, tab):
    """まだ何も変えていなければ、失うものは無いので、聞かずに新しい並びにする。"""
    _open_editor(tab, board)
    _save(board, dashboard={"columns": 2, "cards": [{"view": "stock"}]})
    tab.wait_for(f"{ORDER_JS}('#edit-cards')[0] === '在庫一覧'")
    assert _status(tab) == "変更はありません"


def test_warning_goes_away_when_someone_undoes_their_layout(board, tab):
    before = _dashboard(board)
    _open_editor(tab, board)
    _click(tab, "前へ", "棚列別の保管率")
    mine = _order(tab)
    text = 'document.getElementById("edit-status").innerText'
    _save(board, dashboard={"columns": 1})
    tab.wait_for(f'{text}.includes("今の変更は保存できません")')
    _save(board, dashboard=before)
    tab.wait_for(f'{text} === "保存していない変更があります"')
    _click(tab, "保存")
    _wait_for_board(tab)
    assert _texts(tab, ".dash-card-title") == mine


@pytest.mark.parametrize("more", [False, True], ids=["same", "changed-further"])
def test_my_own_save_is_not_taken_for_someone_elses(board, tab, more):
    """保存は届いていて、その返事だけが届かなかった。"""
    _open_editor(tab, board)
    _click(tab, "前へ", "棚列別の保管率")
    tab.eval("""window.real = fetch; window.fetch = async (url, init) => {
        const reply = await real(url, init);
        if (init.method === "PATCH") throw new Error("offline");
        return reply; }; 1""")
    _click(tab, "保存")
    tab.wait_for("""document.getElementById("edit-status").innerText
        .includes("もう一度「保存」を押してください")""")
    assert [card["view"] for card in _dashboard(board)["cards"]][1] == "usage"
    tab.eval("window.fetch = real; 1")
    if more:
        _click(tab, "前へ", "安全在庫割れ")
    mine = [*_order(tab, "#edit-kpis"), *_order(tab)]
    _click(tab, "保存")
    _wait_for_board(tab)
    assert _texts(tab, ".kpi-title, .dash-card-title") == mine


@pytest.mark.parametrize("change", ["前へ", "最初の配置に戻す"])
def test_expired_login_keeps_the_draft(board, tab, change):
    _save(board, dashboard={"columns": 1})
    _open_editor(tab, board)
    _click(tab, change, *(["棚列別の保管率"] if change == "前へ" else []))
    mine = _order(tab)
    tab.send("Network.clearBrowserCookies")
    _click(tab, "保存")
    tab.wait_for("!!document.querySelector('#edit-status a')")
    link = tab.eval("""(() => { const link = document.querySelector("#edit-status a");
        return [link.innerText, decodeURIComponent(link.getAttribute("href")),
                link.target]; })()""")
    assert link == ["ログインする", ROOT + "/login?next=/?edit=1", "_blank"]
    assert _order(tab) == mine
    # 別のタブでログインすれば、この画面のまま保存できる
    tab.eval(f"""fetch("{ROOT}/api/login", {{ method: "POST",
        body: new URLSearchParams({{ key: "{ADMIN_KEY}" }}) }}).then(() => 1)""")
    _click(tab, "保存")
    _wait_for_board(tab)
    assert _texts(tab, ".dash-card-title") == mine


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("Promise.reject(new Error('offline'))", "サーバーにつながりません"),
        ("new Response('{}', { status: 500 })", "HTTP 500"),
    ],
)
def test_failed_save_says_so_and_keeps_the_draft(board, tab, answer, reason):
    _open_editor(tab, board)
    _click(tab, "前へ", "棚列別の保管率")
    mine = _order(tab)
    tab.eval("""window.real = fetch; window.fetch = (url, init) =>
        init.method === "PATCH"
            ? new Promise((resolve) => (window.reply = resolve)) : real(url, init); 1""")
    _click(tab, "保存")
    assert _status(tab) == "保存しています"
    pointer = Pointer(tab)
    pointer.press(*_grip(tab, mine[0]))
    assert tab.eval("!document.querySelector('.edit-slot')")  # 返事を待つ間は動かせない
    pointer.release()

    tab.eval(f"reply({answer}); 1")
    tab.wait_for(
        f'document.getElementById("edit-status").innerText.includes("{reason}")'
    )
    assert "変更はこの画面に残っています" in _status(tab)
    assert _order(tab) == mine
    tab.eval("window.fetch = real; 1")
    _click(tab, "保存")
    _wait_for_board(tab)
    assert _texts(tab, ".dash-card-title") == mine


@pytest.mark.parametrize(
    ("width", "height", "mobile"),
    [(390, 844, True), (900, 900, False)],
    ids=["phone", "narrow"],
)
def test_edit_tools_fit_and_can_be_pressed_and_read(board, tab, width, height, mobile):
    """スマホと、4 列がいちばん狭くなる幅で。"""
    cards = [{"view": "usage"}, {"view": "stock"}, {"view": "daily", "hidden": True}]
    _save(board, dashboard={"columns": 4, "cards": cards})
    _screen(tab, width, height, mobile=mobile)
    _open_editor(tab, board)
    _click(tab, "後ろへ", "棚列別の保管率")
    problems = tab.eval("""[...document.querySelectorAll(
        "main button, main a, .edit-grip")]
        .filter((el) => el.checkVisibility() && !el.closest("[inert]"))
        .filter((el) => {
            const box = el.getBoundingClientRect();
            const card = (el.closest(".edit-item") ?? document.documentElement)
                .getBoundingClientRect();
            return box.width < 36 || box.height < 36
                || box.left < card.left || box.right > card.right; })
        .map((el) => el.outerHTML)""")
    assert problems == []
    hide = "[...document.querySelectorAll('.edit-hide')].map((el) => el.innerText)"
    assert set(tab.eval(hide)) == {"隠す"}  # 指では、絵だけのボタンの名前が分からない
    assert tab.eval("document.documentElement.scrollWidth") <= width
    for theme in ("light", "dark"):
        tab.eval(f'document.documentElement.setAttribute("data-theme", "{theme}")')
        result = tab.eval(CONTRAST_JS)
        assert result["theme"] == theme
        assert result["failing"] == [], result["failing"]
    assert tab.eval(MISSING_ICONS_JS) == []
    assert tab.errors() == []


def test_long_names_without_spaces_stay_inside_their_cards(board, tab):
    """題を書かないビューは、config.py に書いた英数字の名前で出る。"""
    long = {"title": "defect_rate_by_line_and_product_category_last_90_days"}
    _save(
        board,
        views={"hourly": long, "stock": long, "moves": long},
        kpis={"shipped": long, "received": long},
        alerts=[{"view": "hourly", "column": "a", "op": ">", "value": 0}],
        dashboard={
            "cards": [{"view": "hourly"}, {"view": "stock"}],
            "kpis": [{"kpi": "shipped"}, {"kpi": "received", "hidden": True}],
        },
    )
    # [長い名前の数, カードからはみ出すもの]
    names = f"""(() => {{
        const all = "main a, main button, .kpi-title, .edit-title";
        const names = [...document.querySelectorAll(all)].filter((el) =>
            el.checkVisibility() && el.textContent.includes("{long["title"]}"));
        const right = (el) => el.getBoundingClientRect().right;
        const out = names.filter((el) => {{
            const card = el.closest(".card, .kpi-card, .alert-banner, .view-list a");
            const end = el.getBoundingClientRect().left + el.scrollWidth;
            return Math.max(right(el), end) > right(card); }});
        return [names.length, out.map((el) => el.outerHTML)]; }})()"""
    _screen(tab, 390, 844, mobile=True)
    _open_editor(tab, board)
    assert tab.eval(names) == [5, []]  # 数字・グラフ・表・出していないカード 2 つ
    assert tab.eval("document.documentElement.scrollWidth") == 390
    _open_board(tab, board)
    tab.wait_for("!!document.querySelector('.alert-source')")
    assert tab.eval(names) == [5, []]  # アラート・数字・グラフ・表・そのほかの画面
    assert tab.eval("document.documentElement.scrollWidth") == 390


# ---------------------------------------------------------------------------
# 管理の画面(設定ページ・CSV の取り込み)
# ---------------------------------------------------------------------------


def _login_as_admin(tab: Tab, server: int, page: str) -> None:
    """管理の画面を開き、ログインの画面で管理者の鍵を入れて戻る。"""
    tab.goto(_url(server, page))
    assert tab.eval("location.pathname") == ROOT + "/login"
    assert tab.eval("decodeURIComponent(location.search)") == f"?next={page}"
    _send_admin_key(tab, page)


def _send_admin_key(tab: Tab, page: str) -> None:
    """ログインの画面で管理者の鍵を送り、元のページに戻るのを待つ。"""
    tab.eval(
        f'document.getElementById("key").value = "{ADMIN_KEY}";'
        ' document.querySelector("form").submit(); 1'
    )
    tab.wait_for(f'location.pathname + location.search === "{ROOT}{page}"')
    tab.wait_for("document.readyState === 'complete'")


def _reset_settings(server: int) -> None:
    revision = _settings(server)["revision"]
    status, _ = _request(
        server, "DELETE", f"{ROOT}/api/settings?revision={revision}", headers=ADMIN
    )
    assert status == 200


def _settings_loaded(tab: Tab) -> None:
    tab.wait_for(
        'document.getElementById("settings-app").getAttribute("aria-busy") === "false"'
    )


def _type(tab: Tab, selector: str, value: str) -> None:
    """入力欄に値を入れ、input イベントを出す(利用者の入力と同じ)。"""
    tab.eval(f"""(() => {{ const el = document.querySelector({json.dumps(selector)});
        el.value = {json.dumps(value)};
        el.dispatchEvent(new Event("input", {{ bubbles: true }})); return 1; }})()""")


def test_settings_page_edits_a_view_and_saves_it(server, tab):
    try:
        _save(
            server,
            dashboard={"cards": [{"view": "orders_summary", "width": "wide"}]},
            alert_display={"info": "off"},
        )
        before = _settings(server)["settings"]
        _login_as_admin(tab, server, "/settings")
        _settings_loaded(tab)
        tab.eval('document.querySelector("[data-tab=views]").click(); 1')
        tab.eval('document.querySelector("[data-panel=views] details").open = true; 1')
        title = '[data-panel=views] details input[type="text"]'
        assert tab.eval(f"document.querySelector({json.dumps(title)}).value") == (
            "ユーザー一覧"
        )
        _type(tab, title, "利用者の一覧")
        tab.wait_for('!document.getElementById("btn-save").disabled')
        tab.eval('document.getElementById("btn-save").click(); 1')
        tab.wait_for(
            'document.getElementById("settings-status").className.includes("ok")'
        )
        status, body = _request(server, "GET", ROOT + "/api/views/users_view")
        assert status == 200 and json.loads(body)["title"] == "利用者の一覧"
        # この画面に出していない項目は、保存しても変わらない
        after = _settings(server)["settings"]
        assert after["dashboard"] == before["dashboard"]
        assert after["alert_display"] == before["alert_display"]
        assert "views" in tab.eval("location.hash")  # 保存の後も同じタブのまま
        assert tab.errors() == []
    finally:
        _reset_settings(server)


def test_chart_columns_are_chosen_from_the_columns_of_the_view(charts, tab):
    """列名を知らなくても選べ、SQL を変えて確かめると、候補も変わる。"""
    item = """[...document.querySelectorAll("[data-panel=views] details")]
        .find((d) => d.querySelector("textarea").value.includes("クロワッサン"))"""
    x = f"""[...{item}.querySelectorAll("select")]
        .find((s) => s.labels[0]?.textContent === "横軸の列")"""
    ys = f"""[...{item}.querySelectorAll('[aria-label="縦軸の列"] input')]"""
    chosen = f"{ys}.map((i) => [i.value, i.checked])"
    try:
        _login_as_admin(tab, charts, "/settings")
        _settings_loaded(tab)
        tab.eval('document.querySelector("[data-tab=views]").click(); 1')
        assert tab.eval(f"[...{x}.options].map((o) => o.value)") == ["x", "a"]
        assert tab.eval(chosen) == [["a", True], ["x", False]]
        tab.eval(f"""(() => {{ const sql = {item}.querySelector("textarea");
            sql.value = "SELECT x AS name, a, a * 2 AS b FROM (" + sql.value + ") AS t";
            sql.dispatchEvent(new Event("input")); return 1; }})()""")
        tab.eval('document.getElementById("btn-check").click(); 1')
        tab.wait_for(f"{x}.options.length === 4")  # 無くなった列も、選んである間は残す
        tab.eval(f"""(() => {{ const select = {x}; select.value = "name";
            select.dispatchEvent(new Event("change"));
            {ys}.find((i) => i.value === "b").click(); return 1; }})()""")
        assert tab.eval(chosen) == [["a", True], ["name", False], ["b", True]]
        tab.eval('document.getElementById("btn-save").click(); 1')
        tab.wait_for(
            'document.getElementById("settings-status").className.includes("ok")'
        )
        chart = _settings(charts)["settings"]["views"]["breads"]["chart"]
        assert (chart["x"], chart["y"]) == ("name", ["a", "b"])
        assert tab.errors() == []
    finally:
        _reset_settings(charts)


def test_deleted_views_and_charts_also_leave_the_lists_that_name_them(board, tab):
    """大型表示とダッシュボードの一覧に名前が残ると、保存できず、画面では直せない。"""
    _save(
        board,
        kiosk={"views": ["hourly", "stock"]},
        dashboard={"views": ["hourly", "daily", "usage"]},
    )
    _login_as_admin(tab, board, "/settings")
    _settings_loaded(tab)
    views = "document.querySelectorAll('[data-panel=views] details')"
    delete = f"{views}[0].querySelector('.settings-item__footer button').click()"
    assert "時間帯別の出荷" in _dialog(tab, delete, accept=True)["message"]
    # 削除したので、上から 2 つ目が「日別の出荷」
    tab.eval(f"""[...{views}[1].querySelectorAll("h4")]
        .find((el) => el.textContent === "グラフ")
        .parentNode.querySelector("input").click(); 1""")
    tab.eval('document.getElementById("btn-save").click(); 1')
    tab.wait_for('document.getElementById("settings-status").className.includes("ok")')
    saved = _settings(board)["settings"]
    assert list(saved["views"]) == ["stock", "daily", "moves", "usage"]
    assert saved["views"]["daily"]["chart"] is None
    assert saved["kiosk"]["views"] == ["stock"]
    assert saved["dashboard"]["views"] == ["usage"]
    assert tab.errors() == []


def test_deleting_the_last_view_of_a_list_says_that_all_views_follow(board, tab):
    """空の一覧は「すべて」を表す。消す前に、ほかの画面が出始めることを知らせる。"""
    _save(board, kiosk={"views": ["hourly", "stock"]}, dashboard={"views": ["hourly"]})
    _login_as_admin(tab, board, "/settings")
    _settings_loaded(tab)
    delete = (
        "document.querySelector("
        "'[data-panel=views] .settings-item__footer button').click()"
    )
    asked = [_dialog(tab, delete, accept=True)["message"] for _ in range(2)]
    assert asked == [
        "画面「時間帯別の出荷」を削除します。"
        "ダッシュボードには、残りのグラフをすべて出すようになります。よろしいですか?",
        "画面「在庫一覧」を削除します。大型表示に映す画面がほかに無いので、"
        "残りの画面をすべて順に映すようになります。よろしいですか?",
    ]


def test_settings_check_reports_sql_errors_without_saving(server, tab):
    _login_as_admin(tab, server, "/settings")
    _settings_loaded(tab)
    tab.eval('document.querySelector("[data-tab=views]").click(); 1')
    tab.eval('document.querySelector("[data-panel=views] details").open = true; 1')
    _type(tab, "[data-panel=views] details textarea", "SELECT * FROM userz")
    tab.eval('document.getElementById("btn-check").click(); 1')
    tab.wait_for('!document.getElementById("settings-issues").hidden')
    text = tab.eval('document.getElementById("settings-issues").textContent')
    assert "userz" in text and "エラー" in text
    tab.eval('document.getElementById("btn-save").click(); 1')
    tab.wait_for(
        'document.getElementById("settings-status").className.includes("error")'
    )
    status, _ = _request(server, "GET", ROOT + "/api/views/users_view")
    assert status == 200  # 保存していないので、元の SQL のまま動く
    assert tab.errors() == []


def test_settings_tabs_have_addresses(server, tab):
    """戻るボタンと読み込み直しで、同じタブに戻る。"""
    shown = (
        '[...document.querySelectorAll("[data-panel]")]'
        ".filter((p) => !p.hidden).map((p) => p.dataset.panel).join()"
    )
    _login_as_admin(tab, server, "/settings")
    _settings_loaded(tab)
    assert tab.eval(shown) == "general"
    for name in ("alerts", "kpis"):
        tab.eval(f'document.querySelector("[data-tab={name}]").click(); 1')
        tab.wait_for(f'{shown} === "{name}"')
    tab.eval("history.back(); 1")
    tab.wait_for(f'{shown} === "alerts"')
    tab.eval("window.__beforeReload = true; location.reload(); 1")
    tab.wait_for("window.__beforeReload !== true && document.readyState === 'complete'")
    _settings_loaded(tab)
    assert tab.eval(shown) == "alerts"


def test_intervals_are_entered_in_seconds(server, tab):
    """config.py はミリ秒、画面は秒。空のままなら、保存せずに項目の名前で知らせる。"""
    seconds = '[data-panel=general] input[type="number"]'
    kiosk_seconds = '[data-panel=display] input[type="number"]'
    issues = 'document.getElementById("settings-issues").textContent'
    try:
        _save(server, refresh_interval_ms=1500)
        _login_as_admin(tab, server, "/settings")
        _settings_loaded(tab)
        assert tab.eval(f"document.querySelector('{seconds}').value") == "1.5"
        _type(tab, seconds, "")
        _type(tab, kiosk_seconds, "")
        tab.eval('document.getElementById("btn-save").click(); 1')
        tab.wait_for(f'{issues}.includes("更新の間隔が空です")')
        assert "切り替えの間隔が空です" in tab.eval(issues)
        assert _settings(server)["settings"]["refresh_interval_ms"] == 1500
        _type(tab, kiosk_seconds, "5")
        hint = 'document.querySelector("[data-panel=general]").innerText'
        _type(tab, seconds, "2000")  # 前の版ではミリ秒だった
        tab.wait_for(f'{hint}.includes("約 33 分ごとに確かめます")')
        _type(tab, seconds, "2.01")  # 2.01 * 1000 は 2009.99… になる
        tab.wait_for(f'{hint}.includes("この間隔で確かめます")')
        _press_save(tab)
        saved = _settings(server)["settings"]
        assert saved["refresh_interval_ms"] == 2010
        assert saved["kiosk"]["rotate_seconds"] == 5
    finally:
        _reset_settings(server)


def test_settings_made_on_the_page_can_all_be_deleted(server, tab):
    """消すボタンは、変えた設定があるときだけ出る。何が消えるかを確かめてから消す。"""
    try:
        _login_as_admin(tab, server, "/settings")
        _settings_loaded(tab)
        assert tab.eval('document.getElementById("btn-reset")') is None
        _save(server, app_title="消す前の名前")
        tab.goto(_url(server, "/settings"))
        _settings_loaded(tab)
        notice = tab.eval('document.getElementById("settings-notice").innerText')
        assert "画面で変えた設定があります" in notice
        for answer in ("false", "true"):
            assert _settings(server)["customized"] is True
            tab.eval(f"""(() => {{
                window.confirm = (text) => {{ window.__asked = text; return {answer}; }};
                document.getElementById("btn-reset").click(); return 1; }})()""")
            assert "元に戻せません" in tab.eval("window.__asked")
        tab.wait_for('document.getElementById("btn-reset") === null')
        assert _settings(server)["customized"] is False
    finally:
        _reset_settings(server)


#: 現場の人が読む文に出さない言葉。技術者向けの淡い注記には書いてよい
JARGON = [
    "ビュー",
    "KPI",
    "Andon",
    "SSE",
    "ミリ秒",
    "点検",
    "主キー",
    "config.py",
    "MONITOR_",
]


@pytest.mark.parametrize("page", ["/settings", "/upload", "/login?next=/settings"])
def test_admin_pages_use_plain_words(server, tab, page):
    if page.startswith("/login"):
        tab.goto(_url(server, page))
    else:
        _login_as_admin(tab, server, page)
    if page == "/settings":
        _settings_loaded(tab)
    # ダッシュボードのグラフの欄(「大型表示・ダッシュボード」の 2 枚目)は除く
    text = tab.eval(
        """(() => { const main = document.querySelector("main").cloneNode(true);
        main.querySelectorAll(".form-hint, .login-note, [data-panel=display] .card + .card")
            .forEach((el) => el.remove());
        return main.textContent; })()"""
    )
    assert [word for word in JARGON if word in text] == []
    if page == "/settings":  # 画面は、名前(users_view)ではなくタイトルで選ぶ
        display = 'document.querySelector("[data-panel=display] .card").textContent'
        assert "ユーザー一覧" in tab.eval(display)
        assert "users_view" not in tab.eval(display)


#: 開いているアラートのカードと、その中の「いまのデータでは…」
CARD = ".rule__body:not([hidden])"
PREVIEW = f'document.querySelector("{CARD} .rule__preview").innerText'


def _open_alert_tab(tab: Tab, server: int) -> None:
    _login_as_admin(tab, server, "/settings")
    _settings_loaded(tab)
    tab.eval('document.querySelector("[data-tab=alerts]").click(); 1')
    tab.wait_for('!document.querySelector("[data-panel=alerts]").hidden')


def _choose(tab: Tab, name: str, value: str) -> None:
    """開いているカードの文の中で、name の選択肢を選ぶ。"""
    tab.eval(f"""(() => {{
        const el = document.querySelector('{CARD} [aria-label="{name}"]');
        el.value = {json.dumps(value)};
        el.dispatchEvent(new Event("change", {{ bubbles: true }})); return 1; }})()""")


def _press_save(tab: Tab) -> None:
    tab.eval('document.getElementById("btn-save").click(); 1')
    tab.wait_for('document.getElementById("settings-status").className.includes("ok")')


def test_alert_is_edited_with_a_preview_of_the_current_data(server, tab):
    """値を変えると、保存する前に、いまのデータで何行が当てはまるかが分かる。"""
    message = f'{CARD} input[type="text"]'
    head = 'document.querySelector(".rule__head").innerText'
    _, body = _request(server, "GET", ROOT + "/api/views/orders_summary")
    amounts = [row["amount"] for row in json.loads(body)["data"]]
    hits = sum(amount > 10 for amount in amounts)
    try:
        _open_alert_tab(tab, server)
        assert "注文サマリー の amount が 10 より大きい" in tab.eval(head)
        tab.eval('document.querySelector(".rule__head").click(); 1')
        now = f"(amountは今 {min(amounts):g}〜{max(amounts):g})"
        tab.wait_for(
            f'{PREVIEW}.includes("{len(amounts)} 行のうち {hits} 行が当てはまり")'
        )
        assert now in tab.eval(PREVIEW) and ALERT_MESSAGE in tab.eval(PREVIEW)

        _type(tab, f"{CARD} input[type=number]", "999999")
        tab.wait_for(f'{PREVIEW}.includes("当てはまる行はありません{now}")')
        assert ALERT_MESSAGE not in tab.eval(PREVIEW)
        assert "999999 より大きい" in tab.eval(head)
        assert _settings(server)["settings"]["alerts"][0]["value"] == 10

        _type(tab, message, "")
        tab.wait_for(
            f"document.querySelector('{message}').placeholder"
            ' === "amountが 999999 より大きい行があります"'
        )
        _press_save(tab)
        [saved] = _settings(server)["settings"]["alerts"]
        assert (saved["value"], saved["message"]) == (999999, "")
        assert tab.errors() == []
    finally:
        _reset_settings(server)


def test_alert_preview_drops_an_answer_that_comes_too_late(server, tab):
    _open_alert_tab(tab, server)
    tab.eval("""(() => { const send = MonitorCore.send;
        window.asked = []; window.late = false;
        MonitorCore.send = async (method, path, body) => {
            window.asked.push(body.value);
            const answer = await send(method, path, body);
            if (body.value === 1) {
                await new Promise((done) => setTimeout(done, 1500));
                window.late = true;
            }
            return answer; }; return 1; })()""")
    tab.eval('document.querySelector(".rule__head").click(); 1')
    _type(tab, f"{CARD} input[type=number]", "1")
    tab.wait_for("window.asked.includes(1)")
    _type(tab, f"{CARD} input[type=number]", "999999")
    tab.wait_for(f'{PREVIEW}.includes("当てはまる行はありません")')
    assert tab.eval("window.late") is False
    tab.wait_for("window.late")
    tab.cdp.pump(0.2)
    assert "当てはまる行はありません" in tab.eval(PREVIEW)
    assert tab.errors() == []


def test_alert_preview_rounds_the_range_like_a_table_cell(server, tab):
    _open_alert_tab(tab, server)
    tab.eval("""(() => { const send = MonitorCore.send;
        MonitorCore.send = async (...asked) => {
            const answer = await send(...asked);
            Object.assign(answer.data, { min: 0.1 + 0.2, max: 12.345678 });
            return answer; }; return 1; })()""")
    tab.eval('document.querySelector(".rule__head").click(); 1')
    tab.wait_for(f'{PREVIEW}.includes("は今 0.3〜12.35)")')
    assert tab.errors() == []


def test_switching_an_alert_off_clears_it_from_an_open_dashboard(
    server, tab, other_tab
):
    # 保存すると、開いている画面は自分で読み直す。その途中はまだ欄が無い
    banner = 'document.getElementById("alert-banner")?.innerText'
    try:
        other_tab.goto(_url(server, "/"))
        other_tab.wait_for(f'{banner}.includes("{ALERT_MESSAGE}")')
        _open_alert_tab(tab, server)
        tab.eval('document.querySelector(".rule .switch").click(); 1')
        assert "止めています" in tab.eval('document.querySelector(".rule").innerText')
        _press_save(tab)
        other_tab.wait_for(f'{banner} === ""', timeout=15)
        assert _settings(server)["settings"]["alerts"][0]["enabled"] is False
        assert tab.errors() == other_tab.errors() == []
    finally:
        _reset_settings(server)


def test_settings_page_adds_and_deletes_an_alert(server, tab):
    try:
        _open_alert_tab(tab, server)
        tab.eval('document.querySelector(".rules-head button").click(); 1')
        assert tab.eval('document.querySelectorAll(".rule").length') == 2
        focused = "document.activeElement.getAttribute('aria-label')"
        assert tab.eval(focused) == "画面"
        # 画面を選ぶと、その画面のセルの色分けと同じ条件から始まる
        _choose(tab, "画面", "products_view")
        values = f"""[...document.querySelectorAll('{CARD} .sentence [aria-label]')]
            .map((el) => el.value)"""
        assert tab.eval(values) == ["products_view", "price", "500", "<", "warning"]
        _type(tab, f"{CARD} input[type=number]", "300")
        _type(tab, f'{CARD} input[type="text"]', "安い商品があります")
        _press_save(tab)
        added = _settings(server)["settings"]["alerts"][-1]
        assert added == {
            "view": "products_view",
            "column": "price",
            "op": "<",
            "value": 300,
            "level": "warning",
            "message": "安い商品があります",
            "notify": [],
            "enabled": True,
        }

        tab.eval('document.querySelector(".rule__head").click(); 1')
        tab.eval(
            f'document.querySelector("{CARD} .settings-btn--danger").click(); 1'
        )  # 1 件目を消すと、残った 1 件に移る
        assert "安い商品があります" in tab.eval("document.activeElement.innerText")
        _press_save(tab)
        assert _settings(server)["settings"]["alerts"] == [added]
        assert tab.errors() == []
    finally:
        _reset_settings(server)


def test_a_new_alert_leaves_the_others_on_the_screens(server, tab):
    """既にあるアラートの条件は勧めない。同じ条件を打ち込んでも、どちらも画面に出る。"""
    rows = '[...document.querySelectorAll("#alert-banner .alert-text")]'
    values = f"""[...document.querySelectorAll('{CARD} .sentence [aria-label]')]
        .map((el) => el.value)"""
    chart = {"chart": {"type": "bar", "x": "name", "y": "price", "ucl": 900, "lcl": 90}}
    try:
        _save(server, views={"products_view": chart})
        _open_alert_tab(tab, server)
        seen = []
        for view in ["orders_summary"] + ["products_view"] * 4:
            tab.eval('document.querySelector(".rules-head button").click(); 1')
            _choose(tab, "画面", view)
            seen.append(tab.eval(values)[:4])
            _type(tab, f"{CARD} input[type=number]", seen[-1][2] or "10")
            tab.eval('[...document.querySelectorAll(".rule__head")].at(-1).click(); 1')
        assert seen == [
            ["orders_summary", "amount", "", ">"],
            ["products_view", "price", "500", "<"],
            ["products_view", "price", "1000", ">"],
            ["products_view", "price", "900", ">"],
            ["products_view", "price", "90", "<"],
        ]
        _press_save(tab)
        tab.goto(_url(server, "/"))
        for text in (ALERT_MESSAGE, "amountが 10 より大きい"):
            tab.wait_for(f'{rows}.some((row) => row.textContent.startsWith("{text}"))')
        assert tab.errors() == []
    finally:
        _reset_settings(server)


@pytest.mark.parametrize(("width", "height"), [(390, 844), (1024, 768), (1440, 900)])
def test_new_alert_is_not_hidden_behind_the_save_bar(server, tab, width, height):
    """足したカードの条件と結果も、フォーカスした欄も、ヘッダーと下の帯のあいだに見える。"""
    [rule] = _settings(server)["settings"]["alerts"]
    try:
        _save(server, alerts=[rule] * 6)
        _screen(tab, width, height, mobile=width < 600)
        _open_alert_tab(tab, server)
        # なめらかに動く途中の位置を読まない
        tab.eval('document.documentElement.style.scrollBehavior = "auto"; 1')
        tab.eval('document.querySelector(".rules-head button").click(); 1')
        tab.wait_for(f"/行/.test({PREVIEW})")
        hidden = tab.eval(f"""(() => {{
            const top = document.querySelector(".site-header").getBoundingClientRect().bottom;
            const bottom = document.querySelector(".settings-bar").getBoundingClientRect().top;
            const seen = (el) => {{ const box = el.getBoundingClientRect();
                return box.top >= top && box.bottom <= bottom; }};
            const card = document.querySelector("{CARD}");
            const hidden = [...card.querySelectorAll(".sentence, .rule__preview")]
                .filter((el) => !seen(el)).map((el) => el.className || el.ariaLabel);
            for (const el of card.querySelectorAll("input, select, button")) {{
                document.activeElement.blur();
                scrollTo(0, 0);
                el.focus();
                if (!seen(el)) hidden.push(el.ariaLabel || el.type);
            }}
            return hidden; }})()""")
        assert hidden == []
    finally:
        _reset_settings(server)


def test_expired_login_keeps_the_settings_draft(server, tab):
    draft = '[data-panel=general] input[type="text"]'
    try:
        _login_as_admin(tab, server, "/settings")
        _settings_loaded(tab)
        _type(tab, draft, "期限切れの確認")
        tab.send("Network.clearBrowserCookies")
        tab.eval('document.getElementById("btn-save").click(); 1')
        tab.wait_for("!!document.querySelector('#settings-issues a')")
        link = tab.eval("""(() => { const link = document.querySelector("#settings-issues a");
            return [link.getAttribute("href"), link.target]; })()""")
        assert link == [ROOT + "/login?next=/settings", "_blank"]
        tab.eval(f"""fetch("{ROOT}/api/login", {{ method: "POST",
            body: new URLSearchParams({{ key: "{ADMIN_KEY}" }}) }}).then(() => 1)""")
        _press_save(tab)
        assert _settings(server)["settings"]["app_title"] == "期限切れの確認"
    finally:
        _reset_settings(server)


def test_lost_connection_is_told_in_plain_words(server, tab):
    cut = 'window.fetch = () => Promise.reject(new TypeError("offline"));'
    told = (
        'document.querySelector("main").innerText.includes("サーバーにつながりません")'
    )
    _login_as_admin(tab, server, "/settings")
    _settings_loaded(tab)
    tab.eval(f'{cut} document.getElementById("btn-check").click(); 1')
    tab.wait_for(told)

    tab.goto(_url(server, "/form/locations"))
    tab.eval(f"""{cut} document.getElementById("f-code").value = "A-09-09";
        document.querySelector(".btn-submit").click(); 1""")
    tab.wait_for(told)


def test_alert_preview_of_a_view_that_cannot_be_read_says_so(charts, tab):
    rule = {"view": "broken", "column": "a", "op": ">", "value": 0}
    try:
        _save(charts, alerts=[rule])
        _open_alert_tab(tab, charts)
        tab.eval('document.querySelector(".rule__head").click(); 1')
        tab.wait_for(f'{PREVIEW}.includes("この画面のデータを取得できないため")')
    finally:
        _reset_settings(charts)


def test_table_page_leads_to_the_alerts_of_its_view(server, tab):
    """表のリンクから、ログインを挟んでも、その画面のアラートの編集が開く。"""
    follow = "document.querySelector('.page-head a[href*=\"/settings\"]').click(); 1"
    view = f"""document.querySelector('{CARD} [aria-label="画面"]').value"""
    tab.goto(_url(server, "/table/orders_summary"))
    tab.eval(follow)
    tab.wait_for(
        "location.pathname.endsWith('/login') && document.readyState === 'complete'"
    )
    _send_admin_key(tab, "/settings?view=orders_summary")
    _settings_loaded(tab)
    tab.wait_for(f"!!document.querySelector('{CARD}')")
    assert tab.eval(view) == "orders_summary"
    assert tab.eval('document.getElementById("btn-save").disabled') is True

    # アラートの無い画面からは、新しい 1 件を書くところから始まる
    tab.goto(_url(server, "/table/users_view"))
    tab.eval(follow)
    tab.wait_for(
        f'location.pathname === "{ROOT}/settings" && location.hash === "#alerts"'
    )
    tab.wait_for("document.readyState === 'complete'")
    _settings_loaded(tab)
    tab.wait_for(f"!!document.querySelector('{CARD}')")
    assert tab.eval(view) == "users_view"
    assert tab.eval("document.activeElement.getAttribute('aria-label')") == "画面"
    assert tab.eval('document.getElementById("btn-save").disabled') is False
    assert tab.errors() == []


def test_alert_display_is_chosen_on_the_settings_page(server, tab):
    warning = '.display-row.level-warning input[value="{}"]'
    try:
        _open_alert_tab(tab, server)
        # 重大なアラートを隠す選択肢は無い
        off = "[...document.querySelectorAll('.display-row input[value=off]')].length"
        assert tab.eval(off) == 2
        tab.eval(f"document.querySelector('{warning.format('summary')}').click(); 1")
        tab.eval('document.getElementById("btn-discard").click(); 1')
        rows = f"document.querySelector('{warning.format('rows')}').checked"
        assert tab.eval(rows) is True

        tab.eval('document.querySelector(".rule__head").click(); 1')
        tab.wait_for(f'{PREVIEW}.includes("{ALERT_MESSAGE}")')
        folded = "「注意」がほかにもあれば、1 行にまとまります"
        assert folded not in tab.eval(PREVIEW)
        tab.eval(f"document.querySelector('{warning.format('summary')}').click(); 1")
        tab.wait_for(f'{PREVIEW}.includes("{folded}")')
        tab.eval(f"document.querySelector('{warning.format('off')}').click(); 1")
        tab.wait_for(f'{PREVIEW}.includes("「出さない」にしてあります")')
        assert ALERT_MESSAGE not in tab.eval(PREVIEW)
        _press_save(tab)
        display = _settings(server)["settings"]["alert_display"]
        assert (display["critical"], display["warning"]) == ("rows", "off")
        assert tab.errors() == []
    finally:
        _reset_settings(server)


def test_alert_tab_follows_unsaved_changes_of_a_view(server, tab):
    """ほかのタブで変えた画面の名前と、点検で無くなったと分かった列が、すぐに分かる。"""
    head = 'document.querySelector(".rule__head").innerText'
    _login_as_admin(tab, server, "/settings")
    _settings_loaded(tab)
    # 注文サマリーの名前を変え、SQL からアラートの列(amount)を外す
    tab.eval(
        """(() => { const view = [...document.querySelectorAll("[data-panel=views] details")]
        .find((item) => item.querySelector("textarea").value.includes("o.amount"));
        const title = view.querySelector('input[type="text"]');
        title.value = "注文の一覧";
        title.dispatchEvent(new Event("input"));
        const sql = view.querySelector("textarea");
        sql.value = "SELECT id FROM orders";
        sql.dispatchEvent(new Event("input")); return 1; })()"""
    )
    tab.eval('document.querySelector("[data-tab=alerts]").click(); 1')
    tab.wait_for(f'{head}.includes("注文の一覧 の amount が 10")')
    tab.eval('document.getElementById("btn-check").click(); 1')
    tab.wait_for(f'{head}.includes("amount(この列はありません)")')
    tab.eval('document.querySelector(".rule__head").click(); 1')
    columns = f"""[...document.querySelector('{CARD} [aria-label="列"]').options]
        .map((option) => option.value)"""
    assert tab.eval(columns) == ["id", "amount"]
    tab.wait_for(f'{PREVIEW}.includes("この列がないため、このアラートは出ません")')
    assert tab.errors() == []


def test_alert_editor_fits_a_narrow_screen(server, tab):
    """画面の名前が長くても、スマホの幅で横にはみ出さない。"""
    try:
        _save(server, views={"orders_summary": {"title": "注文の一覧(担当者別)" * 6}})
        tab.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True},
        )
        _open_alert_tab(tab, server)
        tab.eval('document.querySelector(".rule__head").click(); 1')
        tab.wait_for(f'{PREVIEW}.includes("{ALERT_MESSAGE}")')
        assert tab.eval("document.documentElement.scrollWidth") <= 390
        widest = """Math.max(...[...document.querySelectorAll(".rule *, .display-row *")]
            .map((el) => el.getBoundingClientRect().right))"""
        assert tab.eval(widest) <= 390 - 16
    finally:
        _reset_settings(server)


def test_saving_next_to_an_old_error_says_so(server, tab):
    """前からあるエラーは保存を止めない。保存で増えたエラーのようには書かない。"""
    try:
        _login_as_admin(tab, server, "/settings")
        _settings_loaded(tab)
        tab.eval("""(() => { const send = MonitorCore.send;
            MonitorCore.send = async (method, path, body) => {
                const answer = await send(method, path, body);
                answer.data.ok = false;
                answer.data.issues = [{ level: "error", message: "表がありません", blocking: false }];
                return answer; }; return 1; })()""")
        _type(tab, '[data-panel=general] input[type="text"]', "前からのエラーの確認")
        _press_save(tab)
        text = tab.eval('document.getElementById("settings-issues").innerText')
        assert "保存しました" in text and "前からあるエラー: 表がありません" in text
    finally:
        _reset_settings(server)


@pytest.mark.parametrize("page", ["/table/users_view", "/"])
def test_open_pages_reload_when_the_settings_are_saved(server, tab, page):
    tab.goto(_url(server, page))
    tab.cdp.pump(1.5)  # SSE の接続・最初のポーリングを待つ
    tab.eval("window.__beforeReload = true; 1")
    try:
        _save(server, views={"users_view": {"title": "読み直しの確認"}})
        tab.wait_for("window.__beforeReload !== true", timeout=15)
        tab.wait_for("document.readyState === 'complete'")
        assert "読み直しの確認" in tab.eval("document.body.textContent")
    finally:
        _reset_settings(server)


def _upload(tab: Tab, path: Path, content: str, mode: str = "append") -> str:
    """CSV を書いて選び、取り込んで、結果の文(たたんである記録を除く)を返す。"""
    path.write_text(content, "utf-8")
    root = tab.send("DOM.getDocument", {"depth": 0})["root"]["nodeId"]
    node = tab.send("DOM.querySelector", {"nodeId": root, "selector": "#u-file"})
    tab.send("DOM.setFileInputFiles", {"nodeId": node["nodeId"], "files": [str(path)]})
    tab.eval(
        f"""(() => {{ window.confirm = () => true;
        document.querySelector("#upload-form [value={mode}]").click();
        document.querySelector("#upload-form [type=submit]").click(); return 1; }})()"""
    )
    result = 'document.getElementById("upload-result")'
    tab.wait_for(f"/ok|error/.test({result}.className)")
    return tab.eval(f"{result}.innerText")


def test_upload_page_imports_a_csv_file(server, tab, tmp_path):
    csv_file = tmp_path / "new_users.csv"
    head = "id,name,email\n"
    row = "901,アップロード太郎,u@example.com\n"

    def imported() -> bool:
        status, body = _request(server, "GET", ROOT + "/api/views/users_view")
        assert status == 200
        return "アップロード太郎" in [r["name"] for r in json.loads(body)["data"]]

    _login_as_admin(tab, server, "/upload")
    tab.eval('document.getElementById("u-table").value = "users"; 1')
    tab.eval('document.getElementById("u-table").dispatchEvent(new Event("change")); 1')
    form = tab.eval('document.getElementById("upload-form").innerText')
    assert "取り込める列: id, name, email(id は、無ければ番号が自動で付きます)" in form
    assert "id が同じ行がもうあるときは、いまの行のままにします" in form
    result = _upload(tab, csv_file, head + row)
    assert "「users」に 1 行足しました(new_users.csv)" in result
    assert imported()

    # もう一度送ると、同じ行と、読めない行の分が分かる
    result = _upload(tab, csv_file, head + row + "abc,名無し,n@example.com\n")
    assert "0 行足しました" in result
    assert "id が同じ行がもうあるため、足さなかった行: 1" in result
    assert "入れなかった行: 1" in result
    assert "new_users.csv 3行目: 'abc' は整数として読めません" in result
    assert "主キー" not in result

    # id の番号は自動で付くので、無くても知らせない。ほかの列が無ければ知らせる
    result = _upload(tab, csv_file, "name\n番号なし\n")
    assert "1 行足しました" in result
    assert "CSV に無かった列: email\n" in result

    # 見出しだけの CSV を足しても、うまくいったとは言わない
    result = _upload(tab, csv_file, head)
    assert "1 行も足していません" in result
    assert "CSV に、入れられる行がありませんでした" in result

    # 入れられる行が無ければ、いまの行は消えない。入れ替えたとは言わない
    result = _upload(tab, csv_file, head, mode="replace")
    assert "入れ替えていません(いまの行はそのままです)" in result
    assert "CSV に、入れられる行がありませんでした" in result
    assert imported()
    assert tab.errors() == []


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("page", ["/settings", "/upload"])
def test_admin_pages_are_readable_in_both_themes(server, tab, page, theme):
    _login_as_admin(tab, server, page)
    tab.eval(f'localStorage.setItem("monitor-theme", "{theme}")')
    if page == "/upload":
        tab.goto(_url(server, page))
        result = tab.eval(CONTRAST_JS)
        assert result["checked"] > 0
        assert result["failing"] == [], result["failing"]
        assert tab.errors() == []
        return
    try:
        # アラートは、すべての重大さと、止めてあるもの・文章の無いものを並べる
        [rule] = _settings(server)["settings"]["alerts"]
        _save(
            server,
            alerts=[
                rule,
                {**rule, "level": "critical", "message": ""},
                {**rule, "level": "info", "enabled": False},
            ],
        )
        tab.goto(_url(server, page))
        _settings_loaded(tab)
        for name in ("general", "views", "kpis", "alerts", "display"):
            tab.eval(f'document.querySelector("[data-tab={name}]").click(); 1')
            tab.wait_for(f'!document.querySelector("[data-panel={name}]").hidden')
            tab.eval(
                'document.querySelectorAll("details").forEach(d => d.open = true); 1'
            )
            if name == "alerts":
                tab.eval(
                    'document.querySelectorAll(".rule__head").forEach(b => b.click()); 1'
                )
                tab.wait_for(
                    'document.querySelectorAll(".rule__preview .alert-item").length === 3'
                )
            tab.cdp.pump(0.2)
            result = tab.eval(CONTRAST_JS)
            assert result["theme"] == theme
            assert result["failing"] == [], (name, result["failing"])
        assert tab.errors() == []
    finally:
        _reset_settings(server)
