"""終わらない SQL に、DB への接続を使い切らせない。

表のロックを待つ SQL も、通信が黙って切れた SQL も、終わらずに接続を 1 本ずつ持ち続ける。画面は
取得し直し、アラートも確かめ直すので、そのたびに実行すると接続が無くなり、ほかの画面も設定も
使えなくなる。そこで、ビューと KPI カードの SQL は、実行中の数を数え、多すぎれば接続を取る前に
待つ。

ロックか、通信が切れたのかは、見分けられない。切れたのなら、新しい接続でやり直せば読める。
ロックなら、待つ SQL が増えるだけになる。そこで、やり直しは、ふつうの SQL と別に数える。ロックが
続いても、やり直しが、ほかの画面の分を使うことはない。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Hashable, Iterator
from contextlib import contextmanager

from ..exceptions import QueryExecutionError

#: 同時に実行する数。
MOST = 12
#: そのうち、実行中のものと同じ SQL の数。データが変わった後の取り直しに要る。
REPEATS = 2
#: このほかに、終わらない SQL をやり直す数。
RETRIES = 3
#: 順番を待つ秒数。これより前に始まって終わらない SQL は、待っても無駄とみなし、やり直す。
PATIENCE = 30.0


class _Run:
    """実行中の SQL。"""

    def __init__(self, sql: Hashable, started: float, retry: bool) -> None:
        #: None は、後から始めた同じ SQL が先に終わったもの。切れた接続で待っているだけとみなす。
        self.sql: Hashable | None = sql
        self.started = started
        #: 終わらない SQL の、やり直しか。
        self.retry = retry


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
            before = [run for run in self._running if run.sql == sql]
            mine = _Run(sql, time.monotonic(), self._never_ends(before))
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

    @staticmethod
    def _never_ends(same: list[_Run]) -> bool:
        return bool(same) and time.monotonic() - same[0].started >= PATIENCE

    def _ahead(self, sql: Hashable) -> float | None:
        """いま実行してよければ None。まだなら、終わるのを待つ SQL を始めた時刻。"""
        if len(self._running) >= MOST + RETRIES:
            return self._running[-1].started
        waiting = [run for run in self._running if run.sql is not None]
        same = [run for run in waiting if run.sql == sql]
        if self._never_ends(same):
            if time.monotonic() - same[-1].started < PATIENCE:
                return same[-1].started
            retries = [run for run in waiting if run.retry]
            # 最後の 1 つは、まだやり直していない SQL に残す
            most = RETRIES - any(run.retry for run in same)
            return None if len(retries) < most else retries[-1].started
        usual = [run for run in waiting if not run.retry]
        if len(usual) >= MOST:
            return usual[-1].started
        repeats = len(usual) - len({run.sql for run in usual})
        return None if not same or repeats < REPEATS else same[-1].started
