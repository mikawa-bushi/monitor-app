"""閾値アラートの評価とエッジ検出(フェーズ1・A)。

各ビューのデータに対しルールを評価し、違反を検出する。発火中アラートの集合を
保持し、新規発火(OFF→ON)と復帰(ON→OFF)のときだけ通知することで、
連続通知を抑制する。

評価の入力はビューの全データだけ(ページ取得の一部の行で評価すると、ページごとに
発火と復帰を繰り返して通知が乱発されるため)。:meth:`AlertEngine.evaluate_view_if_changed`
はデータのハッシュで評価済みかを覚え、同じデータを何度渡されても評価し直さない
(AlertScheduler・GET・一括取得・SSE が共有する)。

並行性(#12): ``_active`` は AlertScheduler(単一ループ)と複数リクエストスレッド
から触られるため、``threading.Lock`` で保護する。発火・復帰の通知もそのロック下で
キューに積み、状態が変わった順に届ける。
通知(#14): 外部送信(webhook/SMTP)はブロッキングなため、同期パスからは
キューに積むだけにし、ワーカースレッドで送る。失敗したチャネルは間隔を倍々に
伸ばして再試行し(``notify_retries``)、終了時は :meth:`AlertEngine.close` で
キューに残った通知を送り切る。
"""

from __future__ import annotations

import contextlib
import logging
import math
import operator
import queue
import threading
from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from ..settings.declarative import AlertRule, MonitorConfig
from ..settings.runtime import AppSettings
from .notifiers import build_notifiers, channel_problem, dispatch

logger = logging.getLogger("monitor_app.alerts")

_OPS: dict[str, Callable[[float, float], bool]] = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}

_SEVERITY = {"info": 0, "warning": 1, "critical": 2}

# 通知キューの 1 件: (channels, subject, body, level)。None は停止サインティネル。
_NotifyItem = tuple[list[str], str, str, str] | None

#: 終了時に未送信の通知を送り切るまで待つ既定の秒数。
DEFAULT_CLOSE_TIMEOUT = 5.0


@dataclass
class ActiveAlert:
    view: str
    column: str
    level: str
    message: str
    count: int  # 違反している行数


def _numbers(column: str, rows: Iterable[dict]) -> Iterator[float]:
    """列の値のうち閾値と比べられるもの(空と、数値として読めない値は飛ばす)。"""
    for row in rows:
        raw = row.get(column)
        if raw is None:
            continue
        try:
            yield float(raw)
        except (TypeError, ValueError):
            continue


def _count_matches(rule: AlertRule, numbers: Iterable[float]) -> int:
    """ルールの条件に当てはまる(違反している)値の数。"""
    compare = _OPS[rule.op]
    return sum(1 for number in numbers if compare(number, rule.value))


def _covers(told: AlertRule, rule: AlertRule) -> bool:
    """``told`` の発生を知らせてあれば、``rule`` の発生は知らせなくてよいか。

    console はサーバーのログなので、通知先に数えない。
    """
    more = set(rule.notify) - {*told.notify, "console"}
    return not more and _SEVERITY[rule.level] <= _SEVERITY[told.level]


def _build_unchecked(view: str, reason: str, count: int) -> ActiveAlert:
    """``count`` 個のルールを確かめられないことを知らせる「注意」(列が空なのは、これだけ)。"""
    return ActiveAlert(
        view=view,
        column="",
        level="warning",
        message=f"{reason}ため、確認できないアラートがあります",
        count=count,
    )


@dataclass
class AlertEngine:
    config: MonitorConfig
    settings: AppSettings
    #: ルールの鍵(_index)→ 発火中のアラート。
    _active: dict[Hashable, ActiveAlert] = field(default_factory=dict)
    #: そのうち、設定を変えたので、次の評価で知らせ直すもの。
    _untold: set[Hashable] = field(default_factory=set)

    def __post_init__(self) -> None:
        self._notifiers = build_notifiers(self.settings)
        # ルールを対象ビューごとに索引化。
        self._by_view = self._index(self.config)
        # _active と評価済みハッシュを保護するロック(#12)。
        self._lock = threading.Lock()
        #: ビュー名 → (評価したデータのハッシュ, スナップショットの通し番号)。
        self._evaluated: dict[str, tuple[Hashable, int | None]] = {}
        #: 最後の評価のときにデータを取れなかったビュー。
        self._unreadable: set[str] = set()
        #: ビュー名 → 最後に評価したデータの列(行が無ければ、列も分からないので None)。
        self._columns: dict[str, set[str] | None] = {}
        # 非同期通知のキューとワーカー(#14)。ワーカーは初回通知時に遅延起動する。
        self._notify_queue: queue.Queue[_NotifyItem] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._worker_lock = threading.Lock()
        self._closing = threading.Event()
        # webhook/SMTP などブロッキング I/O を伴う通知先がある場合のみ
        # 非同期ワーカーを使う。console だけならログ出力のみで即時送る(#14)。
        self._use_async_notify = any(name != "console" for name in self._notifiers)
        self._warn_unusable_channels()

    @staticmethod
    def _index(config: MonitorConfig) -> dict[str, dict[Hashable, AlertRule]]:
        """ビュー → ルールの鍵 → ルール。止めてあるルール(``enabled=False``)は入れない。

        鍵は条件(ビュー・列・比較・閾値)と、同じ条件のルールのうちの何番目か。設定を変えた
        後も、条件が同じなら同じルールとみなす。同じ条件のルールは、どれも別に発火する。
        """
        by_view: dict[str, dict[Hashable, AlertRule]] = {}
        seen: Counter[Hashable] = Counter()
        for rule in config.alerts:
            if not rule.enabled:
                continue
            condition = (rule.view, rule.column, rule.op, rule.value)
            by_view.setdefault(rule.view, {})[condition, seen[condition]] = rule
            seen[condition] += 1
        return by_view

    def _describe(self, rule: AlertRule) -> str:
        """画面と通知に出す文(``message`` の無いルールは、列の見出しと条件から作る)。"""
        labels = self.config.views[rule.view].labels
        return rule.describe(labels.get(rule.column, ""))

    def _build_alert(self, rule: AlertRule, count: int) -> ActiveAlert:
        return ActiveAlert(
            view=rule.view,
            column=rule.column,
            level=rule.level,
            message=self._describe(rule),
            count=count,
        )

    def reconfigure(self, config: MonitorConfig) -> None:
        """ルールを差し替える(画面で設定を変えたとき。サーバーは止めない)。

        消えたルール・止めたルール・条件(ビュー・列・比較・閾値)を変えたルールの発火中の
        アラートは、通知せずに解除する(ルールが無くなったので「復帰」とは言えない)。
        評価済みの記録を捨て、次の評価で全ビューを新しいルールで評価し直す(違反していれば、
        条件を変えたルールは新しく発火して通知する)。条件のほかだけを変えたルールは発火中の
        まま、すぐに新しい値で出す。重大さを上げたか通知先を足したなら、次の評価で知らせ直す。
        同じ条件だった別のルールの発火を引き継いだとき(2 つのルールの閾値を続けて変えた
        など)も同じで、重大なアラートを知らせずに終わらない。
        """
        by_view = self._index(config)
        rules = {key: rule for group in by_view.values() for key, rule in group.items()}
        with self._lock:
            before = {
                k: r for group in self._by_view.values() for k, r in group.items()
            }
            self.config = config
            self._by_view = by_view
            self._active = {
                key: self._build_alert(rules[key], alert.count)
                for key, alert in self._active.items()
                if key in rules
            }
            self._untold = {
                key
                for key in self._active
                if key in self._untold or not _covers(before[key], rules[key])
            }
            self._evaluated.clear()
            self._columns.clear()
        self._warn_unusable_channels()

    # ------------------------------------------------------------------
    # 起動時の検証
    # ------------------------------------------------------------------
    def _warn_unusable_channels(self) -> None:
        """未知のチャネルや接続情報が未設定のチャネルを 1 つにつき 1 回だけ警告する。

        どちらも従来どおり console へ出力される(通知が届かないことに気付けるように)。
        """
        warned: set[str] = set()
        for rule in self.config.alerts:
            for name in rule.notify:
                if name in warned:
                    continue
                warned.add(name)
                problem = channel_problem(name, self.settings, self._notifiers)
                if problem:
                    logger.warning(
                        "アラート(ビュー '%s')の通知先 '%s': %s",
                        rule.view,
                        name,
                        problem,
                    )

    # ------------------------------------------------------------------
    # 通知(非ブロッキング)
    # ------------------------------------------------------------------
    def _ensure_worker_locked(self) -> None:
        worker = self._worker
        if worker is not None and worker.is_alive():
            return
        t = threading.Thread(
            target=self._drain_notifications,
            args=(self._notify_queue, self._closing),
            name="alert-notifier",
            daemon=True,
        )
        t.start()
        self._worker = t

    def _drain_notifications(
        self,
        items: queue.Queue[_NotifyItem] | None = None,
        closing: threading.Event | None = None,
    ) -> None:
        items = items if items is not None else self._notify_queue
        closing = closing if closing is not None else self._closing
        while True:
            item = items.get()
            if item is None:  # 停止サインティネル
                return
            channels, subject, body, level = item
            retries = getattr(self.settings, "notify_retries", 0)
            try:
                dispatch(
                    self._notifiers,
                    channels,
                    subject=subject,
                    body=body,
                    level=level,
                    retries=0 if closing.is_set() else retries,
                    wait=closing.wait,
                )
            except Exception:  # 通知失敗・終了時の logging 失敗で
                # ワーカースレッドを死なせない(ベストエフォートで記録)。
                with contextlib.suppress(Exception):
                    logger.warning("通知ディスパッチに失敗しました", exc_info=True)

    def _enqueue(
        self, channels: list[str], subject: str, body: str, level: str
    ) -> None:
        if not self._use_async_notify:
            # console のみ(ブロッキング I/O 無し)は同期送信で十分。
            dispatch(self._notifiers, channels, subject=subject, body=body, level=level)
            return
        # close() のキュー差し替えと競合しないよう、起動と投入をまとめてロック下で行う
        # (停止サインティネルより後ろに積まれて取り残されることがない)。
        with self._worker_lock:
            self._ensure_worker_locked()
            self._notify_queue.put((list(channels), subject, body, level))

    def close(self, timeout: float = DEFAULT_CLOSE_TIMEOUT) -> bool:
        """キューに残った通知を送り切ってからワーカーを止める(終了時に呼ぶ)。

        送信に失敗しているチャネルは再試行の待ちを打ち切り、もう 1 回だけ試す。
        ``timeout`` 秒以内に終われば True。終わらなければ警告を残して諦める
        (ワーカーはデーモンスレッドなのでプロセスの終了は妨げない)。呼んだ後も
        エンジンは使える(次の通知で新しいワーカーが起動する)。
        """
        with self._worker_lock:
            worker, items, closing = self._worker, self._notify_queue, self._closing
            self._worker = None
            self._notify_queue = queue.Queue()
            self._closing = threading.Event()
            if worker is not None and worker.is_alive():
                closing.set()
                items.put(None)  # これより前に積まれた通知を送ってから止まる
        if worker is None or not worker.is_alive():
            if not items.empty():  # ワーカーが止まった後に積まれた分
                self._send_now(items)
            return True
        worker.join(timeout)
        if worker.is_alive():
            logger.warning(
                "未送信のアラート通知を残したまま終了します(%g 秒以内に送り切れません"
                "でした)",
                timeout,
            )
            return False
        return True

    def _send_now(self, items: queue.Queue[_NotifyItem]) -> None:
        """停止済みのキューに残った通知を、この場で 1 回ずつ送る。"""
        while True:
            try:
                item = items.get_nowait()
            except queue.Empty:
                return
            if item is None:
                continue
            channels, subject, body, level = item
            dispatch(self._notifiers, channels, subject=subject, body=body, level=level)

    # ------------------------------------------------------------------
    # 評価
    # ------------------------------------------------------------------
    def note_unreadable(self, view_name: str) -> None:
        """ビューのデータを取れず、評価できなかったことを記録する(次に評価するまで)。

        「アラートはありません」と出したままにしないよう、画面と API に「注意」として出す。
        発火中のアラートは最後に確かめた状態のまま残し、通知はしない。
        """
        with self._lock:
            self._unreadable.add(view_name)

    def evaluate_view(self, view_name: str, rows: list[dict]) -> list[ActiveAlert]:
        """1 つのビューのデータを評価し、発火/復帰時に通知する。

        ``rows`` はビューの全データであること(一部の行で評価すると誤って復帰する)。
        返り値はこのビューに紐づく現在アクティブなアラート。``_active`` の更新と
        通知の投入(キューに積むだけ・非ブロッキング)は同じロック下で行う(2 つの
        スレッドが続けて評価しても、通知が状態の変化と逆の順に届かないように)。
        """
        with self._lock:
            self._unreadable.discard(view_name)
            # 直接渡されたデータで状態が変わるため、評価済みの記録は無効にする。
            self._evaluated.pop(view_name, None)
            results, edges = self._evaluate_locked(view_name, rows)
            self._send_edges(edges)
        return results

    def evaluate_view_if_changed(
        self,
        view_name: str,
        digest: Hashable,
        rows: list[dict],
        *,
        version: int | None = None,
    ) -> bool:
        """データのハッシュ ``digest`` が前回の評価と違うときだけ評価する。

        同じデータを何度評価しても状態は変わらないため、ポーリング・SSE の
        クライアント数やスケジューラの周期に関係なく、評価はデータが変わったときの
        1 回で済む。``version``(スナップショットの通し番号)を渡すと、すでに評価した
        ものより古いデータ(遅れて届いた別スレッドの結果)では評価し直さない。
        評価したら True。
        """
        with self._lock:
            self._unreadable.discard(view_name)
            last = self._evaluated.get(view_name)
            if last is not None:
                last_digest, last_version = last
                if last_digest == digest:
                    return False
                if (
                    version is not None
                    and last_version is not None
                    and version < last_version
                ):
                    return False
            _results, edges = self._evaluate_locked(view_name, rows)
            self._evaluated[view_name] = (digest, version)
            # 状態の変化と同じ順に届くよう、ロック下で投入する(evaluate_view と同じ)。
            self._send_edges(edges)
        return True

    def _evaluate_locked(
        self, view_name: str, rows: list[dict]
    ) -> tuple[list[ActiveAlert], list[tuple[str, AlertRule, ActiveAlert | None]]]:
        results: list[ActiveAlert] = []
        edges: list[tuple[str, AlertRule, ActiveAlert | None]] = []
        self._columns[view_name] = set(rows[0]) if rows else None
        for key, rule in self._by_view.get(view_name, {}).items():
            if self._lacks_column(rule):  # 復帰とは言えないので、発火中なら残す
                continue
            count = _count_matches(rule, _numbers(rule.column, rows))
            was_active = key in self._active
            if count > 0:
                alert = self._build_alert(rule, count)
                self._active[key] = alert
                results.append(alert)
                if not was_active or key in self._untold:  # OFF → ON か、知らせ直すもの
                    edges.append(("fire", rule, alert))
            elif was_active:  # ON → OFF(復帰)
                del self._active[key]
                edges.append(("recover", rule, None))
            self._untold.discard(key)
        return results, edges

    def _send_edges(
        self, edges: list[tuple[str, AlertRule, ActiveAlert | None]]
    ) -> None:
        for kind, rule, alert in edges:
            if kind == "fire" and alert is not None:
                self._notify(rule, alert)
            else:
                self._notify_recovery(rule)

    def _notify(self, rule: AlertRule, alert: ActiveAlert) -> None:
        self._enqueue(
            rule.notify,
            f"異常検知: {rule.view}",
            f"{alert.message}({alert.count} 件)",
            rule.level,
        )

    def _notify_recovery(self, rule: AlertRule) -> None:
        self._enqueue(
            rule.notify,
            f"復帰: {rule.view}",
            f"「{self._describe(rule)}」は解消しました",
            "info",
        )

    def alert_views(self) -> list[str]:
        """アラートルールを持つビュー名の一覧(AlertScheduler 用)。"""
        return list(self._by_view.keys())

    def active_alerts(self) -> list[dict]:
        """現在アクティブな全アラートを辞書のリストで返す。"""
        with self._lock:
            alerts = [*self._active.values(), *self._unchecked()]
            return [self._item(a) for a in alerts]

    def _lacks_column(self, rule: AlertRule) -> bool:
        """最後に評価したデータに、ルールの列が無かったか(名前を変えた、など)。"""
        columns = self._columns.get(rule.view)
        return columns is not None and rule.column not in columns

    def _unchecked(self) -> Iterator[ActiveAlert]:
        """今、確かめられないルールの知らせ。"""
        for view, rules in self._by_view.items():
            if view in self._unreadable:
                yield _build_unchecked(view, "データを取得できない", len(rules))
                continue
            missing = [r.column for r in rules.values() if self._lacks_column(r)]
            for column in dict.fromkeys(missing):
                name = self.config.views[view].labels.get(column) or column
                reason = f"「{name}」という列がない"
                yield _build_unchecked(view, reason, missing.count(column))

    def _item(self, a: ActiveAlert) -> dict[str, Any]:
        """画面と API に渡すアラート 1 件。"""
        return {
            "view": a.view,
            "view_title": self.config.views[a.view].title or a.view,
            "column": a.column,
            "level": a.level,
            "message": a.message,
            "count": a.count,
        }

    def preview(self, rule: AlertRule, payload: dict[str, Any]) -> dict[str, Any]:
        """``rule`` を今のビューのデータ ``payload`` に当てはめた結果(保存する前の試し見)。

        当てはまる行の数え方もアラートの形も、実際の評価と同じ。発火の状態には触れず、
        通知もしない。止めてあるルールも、動かしたときの結果を返す。
        """
        rows = payload["data"]
        numbers = list(_numbers(rule.column, rows))
        finite = [number for number in numbers if math.isfinite(number)]
        matches = _count_matches(rule, numbers)
        name = payload["column_labels"].get(rule.column) or rule.column
        problem = None
        if rule.column not in payload["columns"]:
            problem = f"「{name}」という列がないため、このアラートは出ません"
        elif rows and not numbers:
            problem = f"「{name}」の列に今は数値がないため、このアラートは出ません"
        return {
            "rows": len(rows),
            "matches": matches,
            "min": min(finite, default=None),
            "max": max(finite, default=None),
            "problem": problem,
            "alert": self._item(self._build_alert(rule, matches)),
        }
