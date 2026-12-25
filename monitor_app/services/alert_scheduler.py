"""アラートをバックグラウンドで定期評価する(#13)。

画面(ビュー取得)に依存せず、誰も見ていなくても閾値を評価・通知する。
FastAPI lifespan から asyncio タスクとして起動/停止する(ループと起動/停止は
:class:`~monitor_app.services.periodic.PeriodicTask` が担う)。評価は
:class:`ViewService`(:mod:`view_service`)経由で行うため、ビューキャッシュ
(#18)があれば自動的に共有される。データが前回の評価から変わっていなければ
(スナップショットのハッシュが同じなら)評価し直さない。

ビューの確認は、1 つずつ別のスレッドで行う。表のロックや DB との通信の切断で、SQL が
いつまでも終わらないビューがあっても、ほかのビューのアラートを見逃さないため:
:data:`PATIENCE` 秒待って終わらなければ、そのビューを残して次へ進む。:data:`LIMIT` 秒たっても
終わらなければ、確認できないことを画面に出し、もう 1 つだけ確認を始める(DB との通信が
切れただけなら、新しい接続で直る。増やし続けると、接続を使い切ってしまう)。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING

from ..cancel import TaskStopped, raise_if_stop_requested, stop_scope
from .periodic import PeriodicTask

logger = logging.getLogger("monitor_app.alerts")

if TYPE_CHECKING:
    from .alert_service import AlertEngine
    from .view_service import ViewService


#: 1 つのビューの確認が終わるのを待ち、次のビューへ進むまでの秒数。
PATIENCE = 5.0
#: 終わらない確認をあきらめるまでの秒数(画面も、応答を同じだけ待つ。core.js)。
LIMIT = 60.0


class AlertScheduler(PeriodicTask):
    name = "alert scheduler"
    _log = logger
    # 起動の直後から「アラートはありません」と出したままにしない
    starts_at_once = True

    def __init__(
        self,
        engine: AlertEngine,
        view_service: ViewService,
        interval_seconds: float,
    ) -> None:
        super().__init__(max(interval_seconds, 1.0))
        self.engine = engine
        self.view_service = view_service
        #: ビュー名 → 終わっていない確認のスレッドと、始めた時刻(始めた順)。
        self._checks: dict[str, list[tuple[threading.Thread, float]]] = {}
        #: 最後の確認に失敗したビュー名 → その例外。
        self._failures: dict[str, Exception] = {}

    def _evaluate(self, view_name: str) -> None:
        get_snapshot = getattr(self.view_service, "get_snapshot", None)
        evaluate = getattr(self.engine, "evaluate_view_if_changed", None)
        if get_snapshot is None or evaluate is None:
            # 旧来のインターフェースだけを持つサービス(差し替え・テスト用の代役)。
            payload = self.view_service.get_view(view_name)
            self.engine.evaluate_view(view_name, payload["data"])
            return
        snap = get_snapshot(view_name)
        evaluate(view_name, snap.digest, snap.rows, version=snap.seq)

    def reconfigure(self, interval_seconds: float) -> None:
        """画面で設定を変えたとき(評価の間隔は、次の待ちから変わる)。

        前の設定で始めた確認は、もう待たない(終わらない SQL を直したら、次の評価で確かめる)。
        """
        self.interval = max(interval_seconds, 1.0)
        self._checks = {}

    def run_once(self) -> None:
        """全アラート対象ビューを 1 回評価する(同期)。

        対象のビューは毎回エンジンから得る(画面でアラートを変えたら次の評価から効く)。
        """
        views = self.engine.alert_views()
        for view_name in views:
            raise_if_stop_requested()
            if self._may_start(view_name):
                check = threading.Thread(
                    target=self._check,
                    args=(view_name, self.stopping),
                    name=f"monitor-app {self.name}: {view_name}",
                    daemon=True,
                )
                started = (check, time.monotonic())
                self._checks.setdefault(view_name, []).append(started)
                check.start()
                check.join(PATIENCE)
        for view_name in views:
            failure = self._failures.get(view_name)
            if failure is not None:
                self.note_error(failure)

    def _may_start(self, view_name: str) -> bool:
        """新しい確認を始めてよいか。:data:`LIMIT` 秒たった確認は、ここであきらめる。"""
        checks = [c for c in self._checks.get(view_name, []) if c[0].is_alive()]
        self._checks[view_name] = checks
        if not checks:
            return True
        if time.monotonic() - checks[-1][1] < LIMIT:
            return False
        self._fail(view_name, TimeoutError(f"{LIMIT:g} 秒たっても応答がありません"))
        return len(checks) == 1

    def _check(self, view_name: str, stopping: threading.Event) -> None:
        """1 つのビューを確認する(ビューごとのスレッドで動く)。"""
        try:
            with stop_scope(stopping):
                self._evaluate(view_name)
        except TaskStopped:
            pass
        except Exception as exc:  # noqa: BLE001 - 1 ビューの失敗で全体を止めない
            # あきらめた確認の失敗は、後から始めた確認の結果に代えない
            newest = [check for check, _ in self._checks.get(view_name, [])][-1:]
            if threading.current_thread() in newest:
                self._fail(view_name, exc)
        else:
            self._failures.pop(view_name, None)

    def _fail(self, view_name: str, exc: Exception) -> None:
        previous = self._failures.get(view_name)
        if repr(exc) != repr(previous):  # 同じ失敗は、直るまで 1 回だけ残す
            logger.warning(
                "alert scheduler: ビュー '%s' の評価に失敗: %s", view_name, exc
            )
        self._failures[view_name] = exc
        self.engine.note_unreadable(view_name)

    def tick(self) -> None:
        self.run_once()

    def _log_started(self) -> None:
        self._log.info(
            "alert scheduler started (interval=%.1fs, views=%d)",
            self.interval,
            len(self.engine.alert_views()),
        )
