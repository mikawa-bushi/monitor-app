"""終わらない SQL に、DB への接続を使い切らせない。

表のロックを待つ SQL も、通信が黙って切れた SQL も、終わらずに接続を 1 本ずつ持ち続ける。画面は
取得し直し、アラートも確かめ直すので、そのたびに実行すると接続が無くなり、ほかの画面も設定も
使えなくなる。そこで、ビューと KPI カードの SQL は、実行中の数を数え、多すぎれば接続を取る前に
待つ。

ロックか、通信が切れたのかは、見分けられない。切れたのなら、新しい接続でやり直せば読める。
ロックなら、待つ SQL が増えるだけになる。そこで、間を倍々にあけながら、やり直す。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Hashable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ..exceptions import QueryExecutionError

#: 同時に実行する数。接続は 15 本まで(SQLAlchemy の既定)で、3 本を書き込みと設定に残す。
MOST = 12
#: そのうち、実行中のものと同じ SQL の数。データが変わった後の取り直しに要る。
REPEATS = 2
#: 終わらない SQL と、そのやり直しがこの数になったら、やり直しは 1 つずつにする。プールで休んでいた
#: 接続(5 本まで)がすべて切れていても、いくつも同時にやり直せて、ほかの SQL にも 4 つ残る。
CROWDED = 8
#: 順番を待つ秒数。これより前に始まって終わらない SQL は、待っても無駄とみなす。
PATIENCE = 30.0


@dataclass(eq=False)
class _Run:
    """実行中の SQL。"""

    #: None は、後から始めた同じ SQL が先に終わったもの。切れた接続で待っているだけとみなす。
    sql: Hashable | None
    started: float
    #: 終わらない SQL の、やり直しか。
    retry: bool


class RunningQueries:
    """実行中の SQL(データベースごとに 1 つ)。"""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        #: 始めた順。
        self._running: list[_Run] = []
        self._thread = threading.local()

    @property
    def retrying(self) -> bool:
        """このスレッドは、終わらない SQL のやり直しをしているところか。"""
        return getattr(self._thread, "retrying", False)

    @contextmanager
    def turn(self, sql: Hashable, name: str) -> Iterator[None]:
        """順番を待ち、``with`` の間、``sql`` を実行中として数える。

        順番が来なければ、``name`` を書いた :class:`QueryExecutionError` を送出する。
        """
        with self._changed:
            asked = time.monotonic()
            while (latest := self._ahead(sql)) is not None:
                left = min(asked, latest) + PATIENCE - time.monotonic()
                if left <= 0:
                    raise QueryExecutionError(
                        f"{name}: 前に始めた SQL が終わらないため、実行できません"
                        "(表のロックか、時間のかかりすぎる SQL)"
                    )
                self._changed.wait(left)
            now = time.monotonic()
            before = [run for run in self._running if run.sql == sql]
            mine = _Run(sql, now, bool(before) and now - before[0].started >= PATIENCE)
            self._running.append(mine)
        self._thread.retrying = mine.retry
        finished = False
        try:
            yield
            finished = True
        finally:
            self._thread.retrying = False
            with self._changed:
                self._running.remove(mine)
                for run in before if finished else ():
                    run.sql = None
                self._changed.notify_all()

    def _ahead(self, sql: Hashable) -> float | None:
        """いま実行してよければ None。まだなら、終わるのを待つ SQL を始めた時刻。"""
        if len(self._running) >= MOST:
            return self._running[-1].started
        waiting = [run for run in self._running if run.sql is not None]
        same = [run.started for run in waiting if run.sql == sql]
        if not same:
            return None
        first, latest = same[0], same[-1]
        now = time.monotonic()
        if now - first < PATIENCE:
            repeats = len(waiting) - len({run.sql for run in waiting})
            return None if repeats < REPEATS else latest
        # ここからは、やり直し。それまでにかかった時間と同じだけ、間をあける
        if now - latest < max(PATIENCE, latest - first):
            return latest
        stuck = [r for r in waiting if r.retry or now - r.started >= PATIENCE]
        if len(stuck) < CROWDED:
            return None
        # 前のやり直しが終われば、通信が切れていたと分かり、残りもやり直せる
        return max((run.started for run in stuck if run.retry), default=None)
