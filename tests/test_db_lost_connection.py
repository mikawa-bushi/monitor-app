"""通信が黙って切れた接続(DB の機械の電源断など)を、OS が 1 分ほどであきらめる設定。

既定では、答えを待つ SQL は 2 時間、送ったものが届かない SQL は 15 分、接続を持ち続ける。
短すぎると、通信が少し乱れただけで、長くかかる SQL が切れる。本物の DB での動きは
tests/server_db で確かめる。
"""

from __future__ import annotations

import socket
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from monitor_app.db.engine import (
    Database,
    _lift_limit,
    _limit_waiting,
    _notice_lost_connection,
    _postgresql_session_setup,
)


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


each_driver = pytest.mark.parametrize(
    "as_driver",
    [
        lambda sock: SimpleNamespace(_usock=sock),
        lambda sock: SimpleNamespace(_sock=sock),
        lambda sock: sock,
    ],
    ids=["pg8000", "pymysql", "psycopg"],
)


@each_driver
def test_a_silent_connection_is_given_up_after_a_minute(connected, as_driver):
    sock, _ = connected
    _notice_lost_connection(as_driver(sock), None)
    assert 30 < seconds_until_noticed(sock) <= 60


@each_driver
@pytest.mark.skipif(
    not hasattr(socket, "TCP_USER_TIMEOUT"), reason="Linux だけにある設定"
)
def test_what_is_sent_has_a_limit_but_for_a_write(connected, as_driver):
    sock, _ = connected
    limit = (socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT)
    _limit_waiting(as_driver(sock), None)
    assert sock.getsockopt(*limit) / 1000 == 30
    _lift_limit(as_driver(sock), None, None)
    assert sock.getsockopt(*limit) == 0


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


def test_a_closed_connection_still_goes_back_to_the_pool():
    class Closed:
        def fileno(self):
            raise RuntimeError("the connection is closed")

    _limit_waiting(Closed(), None)  # 例外を出すと、プールの枠が減ったままになる
    _limit_waiting(None, None)  # 使っている間に捨てた接続


def test_a_database_without_the_postgresql_settings_is_used_as_it_is():
    """PostgreSQL と互換の DB には、この設定の無いものがある。"""
    ended = []

    class Cursor:
        def execute(self, _sql):
            raise RuntimeError("unrecognized configuration parameter")

        def close(self):
            ended.append("cursor")

    connection = SimpleNamespace(cursor=Cursor, rollback=lambda: ended.append("failed"))
    _postgresql_session_setup(connection, None)
    assert sorted(ended) == ["cursor", "failed"]  # 取り消さないと、次の SQL が失敗する


@pytest.mark.parametrize(
    ("url", "given_up"),
    [
        ("postgresql+pg8000://u:p@127.0.0.1:1/x", True),
        ("mysql+pymysql://u:p@127.0.0.1:1/x", True),
        # 使う人が URL で決めた値は、上書きしない
        ("postgresql+pg8000://u:p@127.0.0.1:1/x?keepalives_idle=300", False),
        ("postgresql+pg8000://u:p@127.0.0.1:1/x?tcp_user_timeout=900", False),
        ("sqlite://", False),
    ],
)
def test_which_databases_are_given_up(url, given_up):
    db = Database(url)
    try:
        engine = db.engine
        assert event.contains(engine, "connect", _notice_lost_connection) is given_up
        assert event.contains(engine, "checkin", _limit_waiting) is given_up
        assert event.contains(engine, "checkout", _lift_limit) is given_up
    finally:
        db.dispose()
