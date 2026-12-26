"""KPI サマリーカードの評価(フェーズ2・E)。

各カードはスカラー 1 値を返す SELECT を持つ。読み取り専用接続で実行し、
目標との比較で状態(good / bad / neutral)を付けて返す。全カードの評価結果は
ビューと同じ共有キャッシュに載せ、ホーム・Kiosk の定期ポーリングでデータが
変わっていなければ再評価しない。
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..db.engine import Database
from ..db.gate import fetch_gate
from ..settings.declarative import KpiCard, MonitorConfig
from .view_cache import ViewCache
from .view_service import is_time_relative

logger = logging.getLogger("monitor_app.kpi")

#: 書式の中の、小数点以下の桁数("{:,.0f}" の 0)。
_DIGITS = re.compile(r"(\{[^{}]*\.)(\d+)([f%]\})")


def _write(fmt: str, value: float, holds: Callable[[float], bool]) -> str:
    """value を書式 fmt で書く。丸めた数字で holds が成り立たなければ、成り立つまで桁を足す。"""
    match = _DIGITS.search(fmt)
    if match:
        scale = 100 if match[3] == "%}" else 1
        digits = int(match[2])
        while digits < 15 and not holds(round(value * scale, digits) / scale):
            digits += 1
        fmt = _DIGITS.sub(rf"\g<1>{digits}\g<3>", fmt)
    try:
        return fmt.format(value)
    except (ValueError, KeyError, IndexError, TypeError):
        # 書けない形式("{}{}"・"{:d}" など)は値をそのまま出す(check が警告する)
        return str(value)


def _is_same(a: float, b: float) -> bool:
    """計算の誤差(合計が 74.99999999999999 になるなど)を除けば、同じ数か。"""
    return math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)


def _all_succeeded(cards: list[dict[str, Any]]) -> bool:
    """失敗した KPI を含む結果はキャッシュに残さない(次の呼び出しで評価し直す)。"""
    return not any(card["failed"] for card in cards)


class KpiService:
    def __init__(
        self,
        config: MonitorConfig,
        db: Database,
        cache: ViewCache | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.cache = cache

    def _evaluate_card(self, conn, key: str, card: KpiCard) -> dict[str, Any]:
        value: float | None = None
        failed = False
        try:
            result = conn.execute(text(card.query))
            with fetch_gate(self.db):
                row = result.first()
            if row is not None and row[0] is not None:
                number = float(row[0])
                # NaN と無限大は JSON で送れない。ビューのセルと同じく、値が無いことにする
                value = number if math.isfinite(number) else None
        except (SQLAlchemyError, TypeError, ValueError):
            failed = True
            logger.exception("KPI '%s' の評価に失敗しました", key)
            # 共有コネクションを後続 KPI のため健全な状態(読み取り専用)へ戻す。
            # 戻せなければ、残りの KPI を評価せずに失敗させる。
            self.db.rollback_readonly(conn)

        return {
            "key": key,
            "title": card.title,
            "value": value,
            "display": self._format(card, value),
            "unit": card.unit,
            "target": card.target,
            "target_display": self._format_target(card),
            "higher_is_better": card.higher_is_better,
            "status": self._status(card, value),
            "failed": failed,
            "link_view": card.link_view,
        }

    def _format(self, card: KpiCard, value: float | None) -> str:
        """丸めると達成と未達が逆に見える値(目標 75 に届かない 74.6)は、桁を足して書く。"""
        if value is None:
            return "—"
        status = self._status(card, value)
        return _write(card.format, value, lambda v: self._status(card, v) == status)

    @staticmethod
    def _format_target(card: KpiCard) -> str | None:
        """目標を、値と同じ書式で書く。目標より粗い書式なら、桁を足す。"""
        target = card.target
        if target is None:
            return None
        return _write(card.format, target, lambda v: _is_same(v, target))

    @staticmethod
    def _status(card: KpiCard, value: float | None) -> str:
        """目標との比較で good / bad / neutral を返す。"""
        if value is None or card.target is None:
            return "neutral"
        meets = value >= card.target if card.higher_is_better else value <= card.target
        return "good" if meets or _is_same(value, card.target) else "bad"

    def _compute(self) -> list[dict[str, Any]]:
        with self.db.readonly() as conn:
            return [
                self._evaluate_card(conn, key, card)
                for key, card in self.config.kpis.items()
            ]

    def evaluate_all(self) -> list[dict[str, Any]]:
        """全 KPI を 1 本の読み取り専用コネクションで評価する(#V4)。

        以前は KPI ごとにコネクションを開いており、home/kiosk の定期ポーリングで
        「KPI 枚数 × 頻度」の接続が発生していた。結果は共有キャッシュに載せ、
        失敗した KPI を含む結果は残さない(次の呼び出しで評価し直す)。
        """
        queries = tuple(card.query for card in self.config.kpis.values())

        def turn() -> AbstractContextManager[None]:
            return self.db.running.turn(queries, "KPI カード")

        if self.cache is None:
            with turn():
                return self._compute()
        cards = self.cache.get_or_compute(
            ("kpis", queries),
            self._compute,
            time_relative=any(map(is_time_relative, queries)),
            cacheable=_all_succeeded,
            turn=turn,
        )
        # 呼び出し側が書き換えても共有キャッシュを壊さないようコピーを返す。
        return [dict(card) for card in cards]
