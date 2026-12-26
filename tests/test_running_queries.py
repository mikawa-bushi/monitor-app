"""終わらない SQL を、いつやり直し、いくつまで重ねるか。時計を進めて、1 時間分を確かめる。

ロックを待つ SQL なのか、通信が切れた SQL なのかは、アプリからは見分けられない。どちらでも、
やり直しを増やしすぎず、読めるようになったら読めること。
"""

from __future__ import annotations

import threading
from contextlib import suppress
from types import SimpleNamespace

import pytest

from monitor_app.db import running
from monitor_app.exceptions import QueryExecutionError


@pytest.fixture
def at(monkeypatch):
    """時計。``at.now`` に書いた時刻になる。順番を待つと、待った分だけ進む。"""
    clock = SimpleNamespace(now=0.0)
    clock.monotonic = lambda: clock.now

    class Condition(threading.Condition):
        def wait(self, timeout):
            clock.now += timeout

    threads = SimpleNamespace(Condition=Condition, local=threading.local)
    monkeypatch.setattr(running, "time", clock)
    monkeypatch.setattr(running, "threading", threads)
    return clock


class Database:
    """``run`` で SQL を始める。終わらせなければ、終わらない SQL になる。"""

    def __init__(self) -> None:
        self.running = running.RunningQueries()
        self.endless: list = []

    def run(self, sql: str, *, ends: bool = False) -> bool:
        """始められたか。"""
        turn = self.running.turn(sql, "v")
        with suppress(QueryExecutionError):
            turn.__enter__()
            if ends:
                turn.__exit__(None, None, None)
            else:
                self.endless.append(turn)
            return True
        return False


def test_a_query_that_never_ends_is_tried_again_less_and_less_often(at):
    db = Database()
    started = []
    for at.now in range(0, 3600, 30):
        if db.run("locked"):
            started.append(at.now)
    assert started == [0, 30, 60, 120, 240, 480, 960, 1920]


@pytest.mark.parametrize(
    ("views", "running_at_last"), [(1, 8), (3, 8), (7, 8), (9, 10)]
)
def test_queries_that_never_end_leave_room_for_the_others(at, views, running_at_last):
    db = Database()
    for at.now in range(0, 3600, 30):
        for i in range(views):
            db.run(f"locked {i}")
        for i in range(running.MOST - running_at_last):
            assert db.run(f"other {i}", ends=True)
    assert len(db.endless) == running_at_last


def test_many_lost_queries_are_all_tried_again(at):
    """8 本以上が一度に切れても、1 つずつやり直して、すべて読める。"""
    db = Database()
    views = [f"view {i}" for i in range(running.MOST - 1)]
    for name in views:
        assert db.run(name)
    at.now = 30
    assert [db.run(name, ends=True) for name in views] == [True] * len(views)
    assert at.now == 30


def test_queries_that_are_only_running_do_not_hold_up_the_retries(at):
    db = Database()
    for i in range(6):
        assert db.run(f"lost {i}")
    at.now = 30
    for i in range(3):
        assert db.run(f"other {i}")
    with db.running.turn("lost 0", "v"), db.running.turn("lost 1", "v"):
        assert at.now == 30


def test_a_lost_query_is_forgotten_once_a_later_one_has_ended(at):
    db = Database()
    for name in "aabb":  # 通信が切れたとき、重なりの枠までふさいでいた
        assert db.run(name)
    at.now = 30
    assert db.run("a", ends=True)
    assert db.run("b", ends=True)
    # いつもどおり、データが変わるたびに、待たずに重ねて読める
    assert [db.run("a") for _ in range(1 + running.REPEATS)] == [True] * 3
    assert at.now == 30


def test_only_a_retry_avoids_the_connections_of_before(at):
    db = Database()
    db.run("a")
    at.now = 29
    db.run("a")  # データが変わった後の、いつもの取り直し
    assert not db.running.retrying
    at.now = 60
    with db.running.turn("a", "v"):
        assert db.running.retrying
    assert not db.running.retrying


def test_a_retry_that_failed_does_not_count_as_read(at):
    db = Database()
    db.run("a")
    at.now = 30
    turn = db.running.turn("a", "v")
    turn.__enter__()
    error = QueryExecutionError("接続できない")
    with suppress(QueryExecutionError):
        turn.__exit__(QueryExecutionError, error, None)
    assert db.run("a")  # 前のものは、まだ終わっていないかもしれない
    assert db.running.retrying
