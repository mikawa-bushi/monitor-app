"""終わらない SQL に、DB への接続を使い切らせない。

表のロックや通信の切断で終わらなくなった SQL は、接続を 1 本ずつ持ち続ける。画面は取得し直し、
アラートも確かめ直すので、そのたびに実行すると接続が無くなり、ほかの画面も設定も使えなくなる。
そこで、ビューと KPI カードの SQL は、実行中の数を数え、多すぎれば接続を取る前に待つ。
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Hashable, Iterator
from contextlib import contextmanager

from ..exceptions import QueryExecutionError

#: 同時に実行する数。接続は 15 本まで(SQLAlchemy の既定)で、3 本を書き込みと設定に残す。
MOST = 12
#: そのうち、実行中のものと同じ SQL の数。データが変わった後の取り直しと、通信が切れて
#: 終わらない実行のやり直しに要る。
REPEATS = 2
#: 順番を待つ秒数。これより前に始まって終わらない SQL は、待っても無駄とみなす。
PATIENCE = 30.0


class RunningQueries:
    """実行中の SQL(データベースごとに 1 つ)。"""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        #: SQL と、始めた時刻。始めた順。
        self._running: list[tuple[Hashable, float]] = []

    @contextmanager
    def turn(self, sql: Hashable, name: str) -> Iterator[None]:
        """順番を待ち、``with`` の間、``sql`` を実行中として数える。

        順番が来なければ、``name`` を書いた :class:`QueryExecutionError` を送出する。
        """
        with self._changed:
            asked = time.monotonic()
            while ahead := self._ahead(sql):
                _, latest = ahead[-1]
                left = min(asked, latest) + PATIENCE - time.monotonic()
                if left <= 0:
                    raise QueryExecutionError(
                        f"{name}: 前に始めた SQL が終わらないため、実行できません"
                        "(表のロックか、時間のかかりすぎる SQL)"
                    )
                self._changed.wait(left)
            mine = (sql, time.monotonic())
            self._running.append(mine)
        try:
            yield
        finally:
            with self._changed:
                self._running.remove(mine)
                self._changed.notify_all()

    def _ahead(self, sql: Hashable) -> list[tuple[Hashable, float]]:
        """どれかが終われば順番が来る、実行中の SQL。空なら、いま実行してよい。"""
        if len(self._running) >= MOST:
            return self._running
        count = Counter(running for running, _ in self._running)
        if sql not in count or len(self._running) - len(count) < REPEATS:
            return []
        # 重なりの枠は、ほかの SQL の重なりが終わっても空く
        return [run for run in self._running if run[0] == sql or count[run[0]] > 1]
