"""通信が黙って切れた接続(DB の機械の電源断など)に、OS が早く気づくように設定すること。

既定では 2 時間気づかず、答えを待つ SQL が終わらないため、そのビューが読めないままになる。
"""

from __future__ import annotations

import socket
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from monitor_app.db.engine import Database, _notice_lost_connection
from monitor_app.services.view_cache import ViewCache


@pytest.fixture
def connected():
    with (
        socket.create_server(("127.0.0.1", 0)) as server,
        socket.create_connection(server.getsockname()) as sock,
        server.accept()[0] as database,
    ):
        yield sock, database


def seconds_until_noticed(sock: socket.socket) -> int:
    """通信が途絶えてから、OS が接続をあきらめるまでの秒数。"""
    assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
    start = getattr(socket, "TCP_KEEPIDLE", None) or socket.TCP_KEEPALIVE  # macOS
    idle, interval, count = (
        sock.getsockopt(socket.IPPROTO_TCP, option)
        for option in (start, socket.TCP_KEEPINTVL, socket.TCP_KEEPCNT)
    )
    return idle + interval * count


@pytest.mark.parametrize(
    "as_driver",
    [
        lambda sock: SimpleNamespace(_usock=sock),
        lambda sock: SimpleNamespace(_sock=sock),
        lambda sock: sock,
    ],
    ids=["pg8000", "pymysql", "psycopg"],
)
def test_a_lost_connection_is_noticed_before_a_view_is_run_again(connected, as_driver):
    # 後から実行し直す SQL が、切れた接続をプールから受け取らない
    sock, _ = connected
    _notice_lost_connection(as_driver(sock), None)
    assert seconds_until_noticed(sock) < ViewCache(ttl_ms=0).wait_timeout


@pytest.mark.parametrize("name", ["_usock", "_sock"])
def test_the_driver_still_waits_for_its_answer(connected, name):
    sock, database = connected
    socket.setdefaulttimeout(5)  # config.py に書いてあることがある
    try:
        _notice_lost_connection(SimpleNamespace(**{name: sock}), None)
    finally:
        socket.setdefaulttimeout(None)
    threading.Timer(0.2, database.sendall, (b"answer",)).start()
    assert sock.makefile("rb").read(6) == b"answer"


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="UNIX ソケットが無い")
def test_a_connection_that_cannot_be_checked_is_used_as_it_is():
    one, other = socket.socketpair(socket.AF_UNIX)
    with one, other:
        _notice_lost_connection(SimpleNamespace(_usock=one), None)
        one.sendall(b"x")
        assert other.recv(1) == b"x"
    _notice_lost_connection(object(), None)  # ソケットの分からないドライバ


@pytest.mark.parametrize(
    ("url", "ours"),
    [
        ("postgresql+pg8000://u:p@127.0.0.1:1/x", True),
        ("mysql+pymysql://u:p@127.0.0.1:1/x", True),
        # 使う人が URL で決めた値は、上書きしない
        ("postgresql+pg8000://u:p@127.0.0.1:1/x?keepalives_idle=300", False),
        ("sqlite://", False),
    ],
)
def test_which_databases_are_checked(url, ours):
    db = Database(url)
    try:
        assert event.contains(db.engine, "connect", _notice_lost_connection) is ours
    finally:
        db.dispose()
