"""MCP のエンドポイント(``POST /mcp``)。AI エージェントが使うツールと、通信の決まり。

応答の形は、公式のスキーマ(2026-07-28・2025-11-25・2025-06-18)から書き写した。
"""

from __future__ import annotations

import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal

import anyio
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

import monitor_app
from monitor_app import (
    AlertRule,
    ChartDef,
    KpiCard,
    MonitorConfig,
    TableDef,
    ViewDef,
)
from monitor_app.main import create_app
from monitor_app.services import agent_tools, view_service
from monitor_app.settings.runtime import AppSettings

MODERN = "2026-07-28"
LEGACY = ["2025-11-25", "2025-06-18"]
META = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
SERVER = {
    "name": "monitor-app",
    "title": "第 1 工場",
    "version": monitor_app.__version__,
}
TOOL_NAMES = ["list_data", "read_data", "list_alerts", "get_kpis"]
READINGS = [{"id": i, "temp": 70.0 + i, "note": f"n{i}"} for i in range(1, 6)]


def _config() -> MonitorConfig:
    return MonitorConfig(
        app_title="第 1 工場",
        tables={"t": TableDef(columns={"id": "int", "temp": "float", "note": "str"})},
        views={
            "temps": ViewDef(
                query="SELECT id, temp FROM t ORDER BY id",
                title="温度",
                description="炉の温度",
                group="炉",
                labels={"temp": "温度[℃]"},
                chart=ChartDef(x="id", y="temp", ucl=80, lcl=60),
            ),
            "notes": ViewDef(query="SELECT note FROM t ORDER BY id"),
            "broken": ViewDef(query="SELECT secret_column FROM t"),
        },
        alerts=[
            AlertRule(view="temps", column="temp", op=">", value=74, level="critical"),
            AlertRule(view="temps", column="temp", op="<", value=0, enabled=False),
        ],
        kpis={
            "max": KpiCard(title="最高", query="SELECT MAX(temp) FROM t", target=80),
            "bad": KpiCard(title="失敗", query="SELECT secret_column FROM t"),
        },
    )


def _client(config: MonitorConfig | None = None, rows=READINGS, **settings):
    settings = AppSettings(_env_file=None, database_url="sqlite://", **settings)
    app = create_app(config or _config(), settings)
    # TestClient は既定で例外を投げ直すので、500 を見落とさない
    client = TestClient(app)
    headers = {"X-API-Key": settings.api_key} if settings.api_key else {}
    if rows:
        res = client.post("/api/ingest/t", json=rows, headers=headers)
        assert res.status_code == 200
    return client


@pytest.fixture
def client():
    return _client()


def _modern(client, method, params=None, *, url="/mcp", meta=META, **headers):
    """今の版の要求を送る。``headers`` の None は、そのヘッダを送らない。"""
    params = dict(params or {})
    sent = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if "name" in params:
        sent["Mcp-Name"] = params["name"]
    sent |= {name.replace("_", "-"): value for name, value in headers.items()}
    if meta is not None:
        params["_meta"] = meta
    return client.post(
        url,
        json={"jsonrpc": "2.0", "id": "a-1", "method": method, "params": params},
        headers={name: value for name, value in sent.items() if value is not None},
    )


def _legacy(client, method, params=None, *, version=LEGACY[0], **headers):
    message = {"jsonrpc": "2.0", "id": 7, "method": method}
    if params is not None:
        message["params"] = params
    if version:
        headers["MCP-Protocol-Version"] = version
    return client.post("/mcp", json=message, headers=headers)


def _call(client, tool, /, **arguments):
    """ツールを呼び、(結果の文字列, isError) を返す。"""
    res = _modern(client, "tools/call", {"name": tool, "arguments": arguments})
    assert res.status_code == 200
    result = res.json()["result"]
    [item] = result["content"]
    assert item["type"] == "text"
    return item["text"], result["isError"]


def _data(client, tool, /, **arguments):
    text, failed = _call(client, tool, **arguments)
    assert not failed, text
    return json.loads(text)


def _error(res, status: int) -> dict:
    assert res.status_code == status, res.text
    assert res.json()["jsonrpc"] == "2.0"
    return res.json()["error"]


# ---------------------------------------------------------------------------
# 通信の決まり: 今の版
# ---------------------------------------------------------------------------
def test_modern_client_discovers_lists_and_calls(client):
    res = _modern(client, "server/discover")
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/json"
    body = res.json()
    assert "list_data" in body["result"].pop("instructions")
    assert body == {
        "jsonrpc": "2.0",
        "id": "a-1",
        "result": {
            "resultType": "complete",
            "supportedVersions": [MODERN, *LEGACY],
            "capabilities": {"tools": {}},
            "ttlMs": 300_000,
            "cacheScope": "private",
            "_meta": {"io.modelcontextprotocol/serverInfo": SERVER},
        },
    }

    result = _modern(client, "tools/list").json()["result"]
    assert [tool["name"] for tool in result.pop("tools")] == TOOL_NAMES
    assert result == {
        "resultType": "complete",
        "ttlMs": 300_000,
        "cacheScope": "private",
        "_meta": {"io.modelcontextprotocol/serverInfo": SERVER},
    }

    call = {
        "name": "read_data",
        "arguments": {"kind": "view", "name": "notes", "limit": 1},
    }
    result = _modern(client, "tools/call", call).json()["result"]
    [item] = result.pop("content")
    assert item["type"] == "text"
    assert json.loads(item["text"])["rows"] == [{"note": "n1"}]
    assert result == {
        "resultType": "complete",
        "isError": False,
        "_meta": {"io.modelcontextprotocol/serverInfo": SERVER},
    }


@pytest.mark.parametrize(
    "headers",
    [
        {"MCP_Protocol_Version": None},
        {"MCP_Protocol_Version": "2025-11-25"},
        {"Mcp_Method": None},
        {"Mcp_Method": "tools/list"},
        {"Mcp_Name": None},
        {"Mcp_Name": "get_kpis"},
        {"Mcp_Name": "=?base64?@@@?="},
    ],
)
def test_modern_headers_must_match_the_body(client, headers):
    res = _modern(client, "tools/call", {"name": "list_data"}, **headers)
    assert _error(res, 400)["code"] == -32020
    assert res.json()["id"] == "a-1"


def test_encoded_name_header_is_decoded_before_comparing(client):
    encoded = f"=?base64?{base64.b64encode(b'list_data').decode()}?="
    res = _modern(client, "tools/call", {"name": "list_data"}, Mcp_Name=encoded)
    assert res.json()["result"]["isError"] is False


@pytest.mark.parametrize("key", [None, "protocolVersion", "clientCapabilities"])
def test_modern_request_needs_its_meta(client, key):
    drop = f"io.modelcontextprotocol/{key}"
    meta = {k: v for k, v in META.items() if k != drop} if key else None
    res = _modern(client, "tools/list", meta=meta)
    assert _error(res, 400)["code"] == -32602


def test_unsupported_version_lists_the_supported_ones(client):
    old = "2024-11-05"
    meta = {**META, "io.modelcontextprotocol/protocolVersion": old}
    for res in (
        _modern(client, "tools/list", meta=meta, MCP_Protocol_Version=old),
        _legacy(client, "tools/list", version=old),
    ):
        error = _error(res, 400)
        assert error["code"] == -32022
        assert error["data"] == {"supported": [MODERN, *LEGACY], "requested": old}


@pytest.mark.parametrize("method", ["initialize", "ping", "resources/list"])
def test_modern_unknown_method_is_404(client, method):
    res = _modern(client, method)
    assert _error(res, 404)["code"] == -32601
    assert res.json()["id"] == "a-1"


# ---------------------------------------------------------------------------
# 通信の決まり: 前の版
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("requested", "answered"),
    [
        ("2025-11-25", "2025-11-25"),
        ("2025-06-18", "2025-06-18"),
        ("2024-11-05", "2025-11-25"),
        (MODERN, "2025-11-25"),
    ],
)
def test_legacy_client_initializes_lists_and_calls(client, requested, answered):
    hello = {
        "protocolVersion": requested,
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }
    res = _legacy(client, "initialize", hello, version=None)
    assert res.status_code == 200
    assert "mcp-session-id" not in res.headers
    body = res.json()
    assert "list_data" in body["result"].pop("instructions")
    assert body == {
        "jsonrpc": "2.0",
        "id": 7,
        "result": {
            "protocolVersion": answered,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER,
        },
    }

    done = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers={"MCP-Protocol-Version": answered},
    )
    assert (done.status_code, done.content) == (202, b"")

    assert _legacy(client, "ping", version=answered).json()["result"] == {}
    listed = _legacy(client, "tools/list", version=answered).json()["result"]
    assert list(listed) == ["tools"]
    assert [tool["name"] for tool in listed["tools"]] == TOOL_NAMES
    call = {
        "name": "read_data",
        "arguments": {"kind": "view", "name": "notes", "limit": 1},
    }
    result = _legacy(client, "tools/call", call, version=answered).json()["result"]
    assert sorted(result) == ["content", "isError"]
    assert json.loads(result["content"][0]["text"])["rows"] == [{"note": "n1"}]


def test_legacy_unknown_method_is_not_404(client):
    for method in ("server/discover", "resources/list"):
        assert _error(_legacy(client, method), 200)["code"] == -32601


# ---------------------------------------------------------------------------
# 通信の決まり: 共通
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"", -32700),
        (b"{", -32700),
        (b"\xff\xfe", -32700),
        (b'{"a":' + b"[" * 200_000, -32700),
        (b'{"jsonrpc":"2.0","id":' + b"9" * 10_000 + b',"method":"ping"}', -32700),
        (b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}', -32700),
        (b"[]", -32600),
        (b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]', -32600),
        (b'"ping"', -32600),
        (b'{"id":1,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":1,"result":{}}', -32600),
        (b'{"jsonrpc":"2.0","id":1,"method":5}', -32600),
        (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":true,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":1.5,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[1]}', -32600),
        (b'{"jsonrpc":"2.0","method":"tools/list"}', -32600),
    ],
)
def test_what_is_not_a_request_is_refused(client, body, code):
    assert _error(client.post("/mcp", content=body), 400)["code"] == code


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"name": None},
        {"name": ["read_data"]},
        {"name": "delete_row"},
        {"name": "list_data", "arguments": [1]},
        {"name": "list_data", "arguments": "x"},
    ],
)
def test_call_that_names_no_tool_is_a_protocol_error(client, params):
    assert _error(_legacy(client, "tools/call", params), 200)["code"] == -32602


@pytest.mark.parametrize("meta", [None, 5, [], {"progressToken": 1}])
def test_odd_meta_from_a_legacy_client_is_ignored(client, meta):
    res = _legacy(client, "tools/list", {"_meta": meta, "cursor": {"x": []}})
    assert len(res.json()["result"]["tools"]) == 4


def test_only_post_is_served(client):
    for method in ("GET", "DELETE"):
        assert client.request(method, "/mcp").status_code == 405


def test_origin_must_be_this_server_or_a_cors_origin():
    def status(client, origin):
        return _legacy(client, "ping", Origin=origin).status_code

    plain = _client(rows=None)
    assert status(plain, "http://testserver") == 200
    for other in ("http://testserver:5173", "http://evil.example", "null", "http://["):
        assert status(plain, other) == 403
    # 別のポートは same-site なので、Sec-Fetch-Site では見分けられない
    res = _legacy(
        plain,
        "ping",
        Origin="http://testserver:5173",
        **{"Sec-Fetch-Site": "same-site"},
    )
    assert res.status_code == 403

    listed = _client(rows=None, cors_origins=["http://tool.example"])
    assert status(listed, "http://tool.example") == 200
    assert status(listed, "http://evil.example") == 403
    assert status(_client(rows=None, cors_origins=["*"]), "http://evil.example") == 200


def test_reading_needs_the_key_only_with_protect_reads():
    key = "k" * 20
    open_reads = _client(api_key=key)
    assert _legacy(open_reads, "tools/list").status_code == 200

    guarded = _client(api_key=key, protect_reads=True)
    for headers in ({}, {"X-API-Key": "wrong"}):
        assert _legacy(guarded, "initialize", {}, **headers).status_code == 401
        assert _modern(guarded, "tools/list", **headers).status_code == 401
    call = {"name": "read_data", "arguments": {"kind": "view", "name": "notes"}}
    res = _legacy(guarded, "tools/call", call, **{"X-API-Key": key})
    assert res.json()["result"]["isError"] is False

    guarded.post("/api/login", data={"key": key})  # 画面のログインでも読める
    assert _legacy(guarded, "tools/list").status_code == 200


def test_served_under_a_root_path():
    client = _client(rows=None, root_path="/monitor")
    for url in ("/mcp", "/monitor/mcp"):
        assert _modern(client, "tools/list", url=url).status_code == 200


# ---------------------------------------------------------------------------
# ツール
# ---------------------------------------------------------------------------
def test_tools_describe_their_arguments_and_only_read(client):
    tools = _modern(client, "tools/list").json()["result"]["tools"]
    for tool in tools:
        assert tool["title"] and tool["description"]
        assert tool["annotations"] == {"readOnlyHint": True, "openWorldHint": False}
        assert tool["inputSchema"]["type"] == "object"
        assert tool["inputSchema"]["additionalProperties"] is False
    by_name = {tool["name"]: tool["inputSchema"] for tool in tools}
    assert by_name["list_data"]["properties"] == {}
    read = by_name["read_data"]
    assert read["required"] == ["kind", "name"]
    limit = read["properties"]["limit"]
    assert (limit["default"], limit["minimum"], limit["maximum"]) == (50, 1, 500)
    assert read["properties"]["offset"]["minimum"] == 0


def test_list_data_tells_what_is_normal(client):
    data = _data(client, "list_data")
    assert abs(datetime.now() - datetime.fromisoformat(data["now"])).seconds < 120
    assert data["tables"] == [
        {
            "name": "t",
            "columns": {"id": "int", "temp": "float", "note": "str"},
            "primary_key": "id",
        }
    ]
    views = data["views"]
    assert [view["name"] for view in views] == ["temps", "notes", "broken"]
    assert views[0] == {
        "name": "temps",
        "title": "温度",
        "description": "炉の温度",
        "group": "炉",
        "labels": {"temp": "温度[℃]"},
        "max_rows": None,
        "chart": {"type": "line", "x": "id", "y": "temp", "ucl": 80.0, "lcl": 60.0},
    }
    assert (views[1]["title"], views[1]["chart"]) == ("notes", None)


def test_read_data_returns_pages(client):
    for kind, name in (("view", "temps"), ("table", "t")):
        page = {"kind": kind, "name": name, "columns": ["id", "temp"], "limit": 2}
        assert _data(client, "read_data", **page) == {
            "columns": ["id", "temp"],
            "total": 5,
            "rows": [{"id": 1, "temp": 71.0}, {"id": 2, "temp": 72.0}],
            "next_offset": 2,
        }
        last = _data(client, "read_data", **page, offset=4)
        assert last["rows"] == [{"id": 5, "temp": 75.0}]
        assert "next_offset" not in last
        beyond = _data(client, "read_data", **page, offset=10**15)
        assert beyond["rows"] == [] and "next_offset" not in beyond


def test_large_rows_are_split_by_size():
    notes = ["a" * 60_000, "b" * 60_000, "c" * 300_000, "d"]
    client = _client(rows=[{"id": i, "note": note} for i, note in enumerate(notes, 1)])
    pages, offset = [], 0
    while offset is not None:
        page = _data(client, "read_data", kind="view", name="notes", offset=offset)
        pages.append([row["note"][0] for row in page["rows"]])
        offset = page.get("next_offset")
    assert pages == [["a"], ["b"], ["c"], ["d"]]


def test_view_cut_by_max_rows_says_so():
    config = _config()
    config.views["notes"].max_rows = 3
    client = _client(config)
    page = _data(client, "read_data", kind="view", name="notes")
    assert (len(page["rows"]), page["total"]) == (3, 3)
    assert "3 行だけ" in page["notes"][0]
    limits = {v["name"]: v["max_rows"] for v in _data(client, "list_data")["views"]}
    assert limits == {"temps": None, "notes": 3, "broken": None}


def test_default_page_is_fifty_rows():
    client = _client(rows=[{"id": i, "note": "x"} for i in range(1, 61)])
    page = _data(client, "read_data", kind="view", name="notes")
    assert (len(page["rows"]), page["next_offset"]) == (50, 50)


def test_values_json_cannot_hold_are_still_readable():
    sql = (
        "SELECT 9e999 AS inf, x'ff00' AS raw, CAST(1.5 AS FLOAT) AS number,"
        " date('2026-01-02') AS day"
    )
    config = MonitorConfig(views={"odd": ViewDef(query=sql)})
    [row] = _data(_client(config, rows=None), "read_data", kind="view", name="odd")[
        "rows"
    ]
    assert row == {"inf": None, "raw": "_wA=", "number": 1.5, "day": "2026-01-02"}


def test_decimals_and_dates_from_the_driver_are_readable(monkeypatch):
    """PostgreSQL と MySQL のドライバが返す型。"""
    row = (Decimal("1.50"), date(2026, 1, 2), datetime(2026, 1, 2, 3, 4), float("nan"))
    monkeypatch.setattr(
        view_service.ViewService,
        "_fetch",
        lambda *_: (["price", "day", "at", "nan"], [row]),
    )
    assert _data(_client(), "read_data", kind="view", name="temps")["rows"] == [
        {"price": "1.50", "day": "2026-01-02", "at": "2026-01-02T03:04:00", "nan": None}
    ]


def test_wrong_arguments_say_how_to_fix_them(client):
    text, failed = _call(client, "read_data", kind="view", name="nope")
    assert failed
    for name in ("temps", "notes", "broken"):
        assert name in text
    text, failed = _call(client, "read_data", kind="table", name="temps")
    assert failed and "t" in text.split(": ")[1]
    temps = {"kind": "view", "name": "temps"}
    for arguments, named in (
        ({}, "kind"),
        ({"kind": "query", "name": "temps"}, "view"),
        ({**temps, "limit": 0}, "limit"),
        ({**temps, "limit": 501}, "500"),
        ({**temps, "limit": "many"}, "limit"),
        ({**temps, "offset": -1}, "offset"),
        ({**temps, "page": 2}, "page"),
        (
            {**temps, "where": [{"column": "temp", "op": "like", "value": 1}]},
            "contains",
        ),
        ({**temps, "where": [{"column": "nope", "op": "==", "value": 1}]}, "temp"),
        ({"kind": "view", "name": ["temps"]}, "name"),
    ):
        text, failed = _call(client, "read_data", **arguments)
        assert failed and named in text, text
    assert _call(client, "list_data", x=1)[1]


def test_many_wrong_arguments_are_answered_briefly(client):
    """小さな要求で、長い計算や大きな応答をさせられない。"""
    text, failed = _call(client, "read_data", **{f"k{i}": i for i in range(50_000)})
    assert failed and len(text) < 1000


def test_client_that_leaves_while_sending_is_not_an_error(caplog):
    client = _client()
    sent = []

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), (b"content-length", b"1000")],
    }
    anyio.run(client.app, scope, receive, send)
    assert sent[0]["status"] == 400
    assert "処理されなかった例外" not in caplog.text


def test_broken_sql_is_reported_without_the_sql(client):
    text, failed = _call(client, "read_data", kind="view", name="broken")
    assert failed
    assert "broken" in text
    assert "secret_column" not in text and "SELECT" not in text


def test_unexpected_failure_gives_only_a_reference(client, caplog, monkeypatch):
    def fail(_self):
        raise RuntimeError("SELECT secret_column")

    monkeypatch.setattr("monitor_app.services.kpi_service.KpiService._compute", fail)
    text, failed = _call(client, "get_kpis")
    assert failed
    assert "secret_column" not in text
    ref = text.split("ref=")[1].rstrip(")")
    assert len(ref) == 8 and ref in caplog.text


def test_endless_sql_does_not_hang_the_call(monkeypatch):
    monkeypatch.setattr(view_service, "PATIENCE", 0.1)
    monkeypatch.setattr(agent_tools, "READ_WAIT", 0.2)
    unlock = threading.Event()
    monkeypatch.setattr(
        view_service.ViewService,
        "_fetch",
        lambda *_: unlock.wait(30) and (["a"], [(1,)]),
    )
    try:
        text, failed = _call(_client(), "read_data", kind="view", name="temps")
    finally:
        unlock.set()
    assert failed and "temps" in text


def test_view_that_failed_before_is_waited_for_again(monkeypatch):
    """直ったビューが、少し時間のかかるだけで「応答がない」にならない。"""
    monkeypatch.setattr(view_service, "IMPATIENCE", 0.05)
    client = _client()
    fetch = view_service.ViewService._fetch

    def broken(*_):
        raise OperationalError("SELECT", {}, Exception("no such table"))

    monkeypatch.setattr(view_service.ViewService, "_fetch", broken)
    assert _call(client, "read_data", kind="view", name="temps")[1]

    def slow(*args):
        time.sleep(0.4)
        return fetch(*args)

    monkeypatch.setattr(view_service.ViewService, "_fetch", slow)
    assert _data(client, "read_data", kind="view", name="temps")["total"] == 5


def test_slow_tool_does_not_stop_the_server(monkeypatch):
    started, finish = threading.Event(), threading.Event()

    def wait(_self):
        started.set()
        return [{"failed": not finish.wait(10)}]

    monkeypatch.setattr("monitor_app.services.kpi_service.KpiService._compute", wait)
    with _client() as client, ThreadPoolExecutor() as pool:
        answer = pool.submit(_data, client, "get_kpis")
        assert started.wait(10)
        assert client.get("/api/health").status_code == 200
        finish.set()
        assert answer.result()["kpis"] == [{"failed": False}]


def test_alerts_and_the_rules_that_watch(client):
    client.get("/api/views/temps")  # 画面と同じく、ビューを読むと評価される
    data = _data(client, "list_alerts")
    assert data["alerts"] == client.get("/api/alerts").json()["alerts"]
    assert [(a["view"], a["level"], a["count"]) for a in data["alerts"]] == [
        ("temps", "critical", 1)
    ]
    [rule] = data["rules"]  # 止めてあるルールは出さない
    assert (rule["view"], rule["level"]) == ("temps", "critical")
    assert (rule["column"], rule["op"], rule["value"]) == ("temp", ">", 74)
    assert "温度[℃]" in rule["text"] and "74" in rule["text"]


def test_rows_behind_an_alert_can_be_found(client):
    [rule] = _data(client, "list_alerts")["rules"]
    where = [{key: rule[key] for key in ("column", "op", "value")}]
    found = _data(client, "read_data", kind="view", name=rule["view"], where=where)
    assert found["rows"] == [{"id": 5, "temp": 75.0}]


def test_dropped_table_is_reported_without_the_sql(client):
    client.app.state.services.registry.metadata.drop_all(
        client.app.state.services.db.engine
    )
    text, failed = _call(client, "read_data", kind="table", name="t")
    assert failed and "'t'" in text
    assert "SELECT" not in text and "no such table" not in text


def test_kpis_are_the_ones_on_the_page(client):
    kpis = _data(client, "get_kpis")["kpis"]
    assert kpis == client.get("/api/kpis").json()["kpis"]
    assert [(k["key"], k["value"], k["status"], k["failed"]) for k in kpis] == [
        ("max", 75.0, "bad", False),
        ("bad", None, "neutral", True),
    ]


def test_settings_changed_on_the_page_are_seen_at_once(client):
    loaded = client.get("/api/settings").json()
    change = {
        "app_title": "新しい名前",
        "views": {"notes": {"title": "メモ"}},
        "alerts": [],
    }
    res = client.patch(
        "/api/settings", json={"settings": change, "revision": loaded["revision"]}
    )
    assert res.status_code == 200, res.text
    assert _data(client, "list_data")["views"][1]["title"] == "メモ"
    assert _data(client, "list_alerts") == {"alerts": [], "rules": []}
    hello = _legacy(client, "initialize", {"protocolVersion": LEGACY[0]}, version=None)
    assert hello.json()["result"]["serverInfo"]["title"] == "新しい名前"
