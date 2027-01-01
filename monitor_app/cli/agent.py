"""``mcp``: AI エージェントと、動いている monitor-app の間を標準入出力でつなぐ。

MCP の HTTP に対応しないクライアント(Claude Desktop の設定ファイルなど)のため。1 行の
JSON-RPC を ``POST /mcp`` へ送り、答えを 1 行で書く。標準出力には、答えのほかに何も書かない。
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from contextlib import suppress
from typing import Any

#: サーバーが 50 秒で打ち切るので、それより長く待つ。
TIMEOUT = 60.0
_VERSION = "io.modelcontextprotocol/protocolVersion"


def mcp_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "url",
        nargs="?",
        default="http://127.0.0.1:9990",
        help="動いている monitor-app のアドレス(省略時: %(default)s)",
    )


def _header(value: str) -> str:
    """ヘッダの値。ASCII で書けない値は、MCP の決まりで base64 にする。"""
    if value.isascii() and value.isprintable():
        return value
    return f"=?base64?{base64.b64encode(value.encode()).decode()}?="


def _headers(message: dict[str, Any]) -> dict[str, str]:
    """本文から、HTTP で要るヘッダを作る(標準入出力の MCP にはヘッダが無い)。"""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if key := os.environ.get("MONITOR_API_KEY", "").strip():
        headers["X-API-Key"] = key
    params = message.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    if isinstance(meta, dict) and isinstance(meta.get(_VERSION), str):
        named = {
            "MCP-Protocol-Version": meta[_VERSION],
            "Mcp-Method": message.get("method"),
            "Mcp-Name": params.get("name"),
        }
        headers |= {k: _header(v) for k, v in named.items() if isinstance(v, str)}
    return headers


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """転送先に API キーを送らない。転送は、HTTP のエラーとして知らせる。"""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _problem(url: str, exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 401:
            return (
                "キーが要るか、違っています。環境変数 MONITOR_API_KEY に、monitor-app の "
                "API キーを入れてください"
            )
        return f"{url} が HTTP {exc.code} を返しました"
    if isinstance(exc, UnicodeEncodeError):
        return f"{url} か、環境変数 MONITOR_API_KEY に、使えない文字があります"
    if isinstance(exc, ValueError):
        return f"{url} は、monitor-app のアドレスではないようです"
    return f"{url} につながりません。monitor-app が動いているか確かめてください"


def _ask(opener: urllib.request.OpenerDirector, url: str, line: bytes) -> bytes:
    """1 件を送り、答えの 1 行を返す(答えの無い通知なら空)。"""
    fields: dict[str, Any] = {}
    try:
        with suppress(ValueError):  # JSON として読めなければ、サーバーがそう答える
            message = json.loads(line)
            fields = message if isinstance(message, dict) else {}
        request = urllib.request.Request(url, data=line, headers=_headers(fields))
        try:
            with opener.open(request, timeout=TIMEOUT) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()
            if b'"jsonrpc"' not in body:  # 要求の誤りなら、答えは JSON-RPC で返っている
                raise
        # 改行を含まない 1 行の JSON にそろえる。JSON でなければ ValueError
        return json.dumps(json.loads(body)).encode() if body else b""
    except (OSError, ValueError, http.client.HTTPException) as exc:
        if "id" not in fields:
            return b""
        error = {"code": -32000, "message": _problem(url, exc)}
        reply = {"jsonrpc": "2.0", "id": fields["id"], "error": error}
        return json.dumps(reply).encode()


def mcp(url: str) -> None:
    """AI エージェント(Claude Desktop など)を、動いている monitor-app につなぐ。

    人が直接使うコマンドではなく、エージェントの設定に書いて起動させる。
    閲覧にもキーが要るとき(MONITOR_PROTECT_READS=true)は、環境変数 MONITOR_API_KEY で渡す。
    """
    if "://" not in url:
        url = f"http://{url}"
    endpoint = url.rstrip("/").removesuffix("/mcp") + "/mcp"
    # 社内の HTTP プロキシの設定があっても、手元のサーバーへは直接つなぐ
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    writing = threading.Lock()

    def relay(line: bytes) -> None:
        if answer := _ask(opener, endpoint, line):
            with writing:
                sys.stdout.buffer.write(answer + b"\n")
                sys.stdout.buffer.flush()

    # 時間のかかる質問の間も、ほかの質問に答える。デーモンなので、止められたら待たずに終わる
    running: list[threading.Thread] = []
    for line in sys.stdin.buffer:
        if line.strip():
            thread = threading.Thread(target=relay, args=(line,), daemon=True)
            thread.start()
            running = [*(one for one in running if one.is_alive()), thread]
    for thread in running:
        thread.join()
