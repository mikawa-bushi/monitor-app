"""終わらない SQL を、いつやり直し、いくつまで重ねるか。時計を進めて確かめる。

ロックを待つ SQL なのか、通信が切れた SQL なのかは、アプリからは見分けられない。ロックなら、
ほかのビューが読めること。切れたのなら、どのビューも、また読めるようになること。
"""

from __future__ import annotations

import threading
import time
from contextlib import suppress
from types import SimpleNamespace

import pytest

from monitor_app.db import running
from monitor_app.exceptions import QueryExecutionError


class _Waiting(Exception):
    """順番を待つことになった。"""


@pytest.fixture
def at(monkeypatch):
    """時計。``at.now`` に書いた時刻になる。順番を待つと、``at.wait`` を呼ぶ。"""
    clock = SimpleNamespace(now=0.0)
    clock.monotonic = lambda: clock.now

    def wait(timeout: float) -> None:
        clock.now += timeout

    class Condition(threading.Condition):
        def wait(self, timeout):
            clock.wait(timeout)

    clock.wait = wait
    threads = SimpleNamespace(Condition=Condition, local=threading.local)
    monkeypatch.setattr(running, "time", clock)
    monkeypatch.setattr(running, "threading", threads)
    return clock


@pytest.fixture
def at_once(at):
    """:func:`at` と同じ時計。順番を待つことになったら、始めずにあきらめる。"""

    def wait(timeout: float) -> None:
        raise _Waiting

    at.wait = wait
    return at


class Database:
    """``run`` で SQL を始める。終わらせなければ、終わらない SQL になる。"""

    def __init__(self) -> None:
        self.running = running.RunningQueries()
        self.endless: list = []

    def run(self, sql: str, *, ends: bool = False) -> bool:
        """始められたか。"""
        turn = self.running.turn(sql, "v")
        with suppress(QueryExecutionError, _Waiting):
            turn.__enter__()
            if ends:
                turn.__exit__(None, None, None)
            else:
                self.endless.append(turn)
            return True
        return False

    def end(self, number: int = 0) -> None:
        """``number`` 番目に始めた、まだ終わっていない SQL を終わらせる。"""
        self.endless.pop(number).__exit__(None, None, None)


def test_a_query_that_never_ends_is_tried_again_twice(at_once):
    db = Database()
    started = []
    for at_once.now in range(3600):
        if db.run("locked"):
            started.append(at_once.now)
    # 初めの 3 本は、データが変わったときの重なりの分。その後は、30 秒ずつ待って 2 回だけ
    assert started == [0, 1, 2, 32, 62]


@pytest.mark.parametrize("later", [0, 4])
@pytest.mark.parametrize("views", [4, 7, 8, 9])
def test_views_on_a_locked_table_leave_room_for_the_others(at_once, views, later):
    """``later`` 個は、2 分たってから開く。"""
    db = Database()
    # 画面と同じく、初めの 1 つを 5 秒待ち、残りを 0.5 秒おきに始める。その後は、2 秒ごとに求める
    opened = {f"locked {i}": 5 + i / 2 if i else 0 for i in range(views)}
    for name in list(opened)[views - later :]:
        opened[name] += 120
    for half_second in range(1200):
        at_once.now = half_second / 2
        for name, since in opened.items():
            if at_once.now >= since and (at_once.now - since) % 2 == 0:
                db.run(name)
        assert db.run("free", ends=True), f"{at_once.now} 秒後"


def test_lost_queries_are_all_tried_again(at_once):
    """同時に実行できるだけの SQL が一度に切れても、どのビューも、すぐに読める。"""
    db = Database()
    views = [f"view {i}" for i in range(running.MOST)]
    for name in views:
        assert db.run(name)
    at_once.now = 30
    assert [name for name in views if not db.run(name, ends=True)] == []
    # 切れた SQL が終わらないままでも、その後は、いつもどおりに読める
    at_once.now = 32
    assert [name for name in views if not db.run(name, ends=True)] == []
    # ただし、接続は持ったままなので、合わせて 15 本まで
    assert [db.run(name) for name in views[:4]] == [True] * running.RETRIES + [False]


def test_queries_that_are_only_running_do_not_hold_up_the_retries(at_once):
    db = Database()
    for i in range(6):
        assert db.run(f"lost {i}")
    at_once.now = 30
    for i in range(6):
        assert db.run(f"other {i}")
    assert [db.run(f"lost {i}") for i in range(4)] == [True] * running.RETRIES + [False]


def test_an_endless_query_leaves_a_retry_for_a_lost_one(at_once):
    db = Database()
    for at_once.now in range(0, 3600, 30):
        db.run("locked")
    assert db.run("lost")
    at_once.now += 30
    assert db.run("lost")


def test_a_lost_query_is_forgotten_once_a_later_one_has_ended(at_once):
    db = Database()
    for name in "aabb":  # 通信が切れたとき、重なりの枠までふさいでいた
        assert db.run(name)
    at_once.now = 30
    assert db.run("a", ends=True)
    assert db.run("b", ends=True)
    # いつもどおり、データが変わるたびに、待たずに重ねて読める
    assert [db.run("a") for _ in range(4)] == [True] * (1 + running.REPEATS) + [False]


def test_a_later_query_is_not_forgotten_when_an_earlier_one_ends(at_once):
    db = Database()
    for _ in range(1 + running.REPEATS):
        assert db.run("a")
    db.end()
    assert [db.run("a"), db.run("a")] == [True, False]


@pytest.mark.parametrize("views", [4, running.MOST])
def test_the_wait_lasts_while_the_latest_query_may_still_end(at, views):
    """もっと前の SQL が終わらなくても、いちばん新しいものは、まだ終わるかもしれない。"""
    db = Database()
    for at.now in range(views):
        assert db.run(f"view {at.now}")
    if views == running.MOST:
        assert not db.run("new")
        assert at.now == views - 1 + running.PATIENCE
    for i, at.now in enumerate((50, 60, 70)):
        assert db.run(f"view {i}")
    at.now = 75
    assert not db.run("view 3")
    assert at.now == 70 + running.PATIENCE


def test_nobody_waits_longer_than_the_patience(at):
    """順番を待つ間に、ほかの SQL が次々に終わっては始まっても、待つのは 30 秒まで。"""
    db = Database()
    for i in range(running.MOST):
        assert db.run(f"other {i}")

    def someone_is_faster(timeout: float) -> None:
        at.now += min(timeout, 10)
        db.end()
        assert db.run(f"other at {at.now}")

    at.wait = someone_is_faster
    assert not db.run("mine")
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


def test_a_free_place_goes_to_whoever_can_use_it():
    """先に待っていた SQL がまだ始められなくても、後から待つ SQL が、空いた枠をすぐに使う。"""
    queries = running.RunningQueries()
    others = running.MOST - 1 - running.REPEATS
    names = [*["a"] * (1 + running.REPEATS), *[f"other {i}" for i in range(others)]]
    turns = [queries.turn(name, "v") for name in names]
    for turn in turns:
        turn.__enter__()
    read = threading.Event()

    def wait(sql: str, then) -> threading.Thread:
        def run() -> None:
            with queries.turn(sql, "v"):
                then()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        time.sleep(0.2)
        return thread

    threads = [wait("a", lambda: None), wait("new", read.set)]
    turns.pop().__exit__(None, None, None)
    assert read.wait(5)
    for turn in turns:
        turn.__exit__(None, None, None)
    for thread in threads:
        thread.join(5)
        assert not thread.is_alive()
