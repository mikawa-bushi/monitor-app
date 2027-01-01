"""``monitor-app mcp``: 標準入出力と ``POST /mcp`` の間の中継。"""

from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from monitor_app.cli import agent

CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "温度"}}


@pytest.fixture
def server():
    """受けた要求を ``seen`` に残し、``reply`` の (状態, 本文) を返すサーバー。"""
    seen = []
    state = SimpleNamespace(seen=seen, reply=(200, b'{"jsonrpc":"2.0","id":1}'))

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, dict(self.headers), json.loads(body)))
            status, answer = state.reply
            self.send_response(status)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    state.address = f"127.0.0.1:{httpd.server_port}"
    yield state
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def relay(monkeypatch):
    def run(url, *messages):
        lines = "".join(json.dumps(message) + "\n" for message in messages).encode()
        out = io.BytesIO()
        monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=io.BytesIO(lines)))
        monkeypatch.setattr("sys.stdout", SimpleNamespace(buffer=out))
        agent.mcp(url)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    return run


def test_messages_are_relayed_with_the_key(server, relay, monkeypatch):
    monkeypatch.setenv("MONITOR_API_KEY", "secret-key")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")  # 手元へは直接つなぐ
    assert relay(server.address, CALL, CALL) == [{"jsonrpc": "2.0", "id": 1}] * 2
    path, headers, body = server.seen[0]
    assert (path, body) == ("/mcp", CALL)
    assert headers["X-Api-Key"] == "secret-key"
    assert "Mcp-Method" not in headers


def test_current_version_gets_its_headers(server, relay):
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
    relay(
        f"http://{server.address}/mcp",
        {**CALL, "params": {"name": "温度", "_meta": meta}},
    )
    path, headers, _ = server.seen[0]
    assert path == "/mcp"
    assert headers["Mcp-Protocol-Version"] == "2026-07-28"
    assert headers["Mcp-Method"] == "tools/call"
    assert headers["Mcp-Name"] == "=?base64?5rip5bqm?="


def test_notifications_have_no_answer(server, relay):
    server.reply = (202, b"")
    assert relay(server.address, {"jsonrpc": "2.0", "method": "notifications/x"}) == []


def test_protocol_errors_are_passed_on(server, relay):
    refused = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "x"}}
    server.reply = (404, json.dumps(refused).encode())
    assert relay(server.address, CALL) == [refused]


@pytest.mark.parametrize(
    ("status", "named"),
    [(401, "MONITOR_API_KEY"), (502, "502"), (302, "302"), (200, "ではないようです")],
)
def test_other_refusals_are_explained(server, relay, status, named):
    server.reply = (status, b"<html>")
    [answer] = relay(server.address, CALL)
    assert answer["id"] == 1 and named in answer["error"]["message"]


def test_stopped_server_is_explained_and_the_relay_goes_on(relay):
    url = "http://127.0.0.1:1"
    answers = relay(url, CALL, {"jsonrpc": "2.0", "method": "notifications/x"}, CALL)
    assert len(answers) == 2
    assert "動いているか" in answers[1]["error"]["message"]


@pytest.mark.parametrize("url", ["http://[::1", "http://日本.example:x", "ftp://a b"])
def test_wrong_address_is_explained(relay, url):
    [answer] = relay(url, CALL)
    assert answer["id"] == 1 and answer["error"]["message"]


def test_odd_keys_do_not_stop_the_relay(server, relay, monkeypatch):
    monkeypatch.setenv("MONITOR_API_KEY", "secret\n")
    assert relay(server.address, CALL) == [{"jsonrpc": "2.0", "id": 1}]
    assert server.seen[0][1]["X-Api-Key"] == "secret"
    monkeypatch.setenv("MONITOR_API_KEY", "鍵")
    [answer] = relay(server.address, CALL)
    assert "MONITOR_API_KEY" in answer["error"]["message"]


def test_answers_are_single_lines(server, relay):
    server.reply = (200, b'{"jsonrpc": "2.0",\n "id": 1}')
    assert relay(server.address, CALL) == [{"jsonrpc": "2.0", "id": 1}]
