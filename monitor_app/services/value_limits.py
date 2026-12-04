"""DB の列が受け付ける値の範囲(D3-06)。

PostgreSQL / MySQL は宣言した文字列の長さと整数の幅を強制するため、SQLite で取り込めた
CSV が 1 つの値(255 文字を超える文字列・32 ビットを超える整数)で取り込み全体の失敗に
なる。SQLite は文字列の長さを強制しないが、整数は宣言した型によらず 64 ビットまで
(sqlite3 はそれを超える整数を送れない)。取り込みはこの範囲を超える値の行を型変換の
失敗と同じく行番号つきの警告を残して読み飛ばし、API は 422 で断り、点検
(``check --data``)は同じ範囲で警告する。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from sqlalchemy import Table, inspect
from sqlalchemy import types as sqltypes
from sqlalchemy.engine import Connection

from .coercion import CoercionError
from .rows import Converter, HeaderPlan, converter_for

logger = logging.getLogger("monitor_app.importer")

#: 整数の型 → ビット数(サブクラスを先に調べる)。
_INT_BITS: tuple[tuple[type, int], ...] = (
    (sqltypes.BigInteger, 64),
    (sqltypes.SmallInteger, 16),
    (sqltypes.Integer, 32),
)
#: SQLite の整数の型 → ビット数(どの整数の型も 64 ビット)。
_SQLITE_INT_BITS: tuple[tuple[type, int], ...] = ((sqltypes.Integer, 64),)
_DB_LABELS = {
    "sqlite": "SQLite",
    "postgresql": "PostgreSQL",
    "mysql": "MySQL",
    "mariadb": "MariaDB",
}
#: メッセージに載せる値の最大の長さ。
_SHOWN = 40
#: 整数・文字列の列の変換関数(制限を確かめる変換に替える対象)。
_TO_INT = converter_for("int")
_TO_STR = converter_for("str")


def _shown(value: str) -> str:
    return value if len(value) <= _SHOWN else value[:_SHOWN] + "…"


class ValueLimits:
    """1 テーブル分の列の制限(文字列の最大長・整数の範囲)。

    呼び出すと、変換済みの行(``{列名: 値}``)が制限に収まればそのまま返し、収まらなければ
    :class:`CoercionError` を送出する。CSV の取り込みは :meth:`guard` で変換と同時に確かめる。
    """

    def __init__(
        self,
        dialect: str,
        lengths: Mapping[str, int],
        ranges: Mapping[str, tuple[int, int]],
    ) -> None:
        self.dialect = dialect
        self.label = _DB_LABELS.get(dialect, dialect)
        self.lengths = dict(lengths)
        self.ranges = dict(ranges)
        self._lengths = list(self.lengths.items())
        self._ranges = [(col, lo, hi) for col, (lo, hi) in self.ranges.items()]

    def __bool__(self) -> bool:
        return bool(self._lengths or self._ranges)

    def violation(self, column: str, value: Any) -> str | None:
        """``value``(変換済み)が列の制限を超える理由(収まれば None)。"""
        limit = self.lengths.get(column)
        if limit is not None and type(value) is str and len(value) > limit:
            return (
                f"列 {column} の値 '{_shown(value)}' が長すぎます({len(value)} 文字。"
                f"{self.label} のこの列は {limit} 文字まで)"
            )
        bounds = self.ranges.get(column)
        if bounds is not None and type(value) is int:
            lo, hi = bounds
            if not lo <= value <= hi:
                return (
                    f"列 {column} の値 {value} は {self.label} のこの列の整数の範囲"
                    f"({lo}〜{hi})を超えています"
                )
        return None

    def __call__(self, record: dict[str, Any]) -> dict[str, Any]:
        for col, limit in self._lengths:
            value = record.get(col)
            if type(value) is str and len(value) > limit:
                raise CoercionError(self.violation(col, value) or "")
        for col, lo, hi in self._ranges:
            value = record.get(col)
            if type(value) is int and not lo <= value <= hi:
                raise CoercionError(self.violation(col, value) or "")
        return record

    def guard(self, plan: HeaderPlan) -> HeaderPlan:
        """``plan`` と同じ変換で、制限を超える値を :class:`CoercionError` にする。

        制限のある列の変換関数を、変換と同時に制限を確かめる関数に替える。変換した行を
        列ごとに引き直して調べるより速く、大きな CSV の取り込みがほとんど遅くならない。
        """
        cells = [(idx, col, self._checked(col, conv)) for idx, col, conv in plan.cells]
        return replace(plan, cells=cells)

    def _checked(self, column: str, convert: Converter) -> Converter:
        bounds = self.ranges.get(column)
        if bounds is not None and convert is _TO_INT:
            return self._int_within(column, *bounds)
        limit = self.lengths.get(column)
        if limit is not None and convert is _TO_STR:
            return self._str_within(column, limit)
        return convert

    def _int_within(self, column: str, lo: int, hi: int) -> Converter:
        violation = self.violation

        def convert(value: Any) -> Any:
            if type(value) is str and value:
                try:
                    result = int(value)
                except ValueError:
                    pass
                else:
                    if lo <= result <= hi:
                        return result
                    raise CoercionError(violation(column, result) or "")
            result = _TO_INT(value)
            if result is None or lo <= result <= hi:
                return result
            raise CoercionError(violation(column, result) or "")

        return convert

    def _str_within(self, column: str, limit: int) -> Converter:
        violation = self.violation

        def convert(value: Any) -> Any:
            if type(value) is not str:
                value = _TO_STR(value)
                if value is None:
                    return None
            if len(value) > limit:
                raise CoercionError(violation(column, value) or "")
            return value

        return convert


def value_limits(
    column_types: Mapping[str, sqltypes.TypeEngine], dialect: str
) -> ValueLimits | None:
    """列の SQL 型から制限を作る。制限の無い表は None。

    SQLite は文字列の長さを制限せず、整数はどの型も 64 ビットまでにする。
    """
    sqlite = dialect == "sqlite"
    int_bits = _SQLITE_INT_BITS if sqlite else _INT_BITS
    lengths: dict[str, int] = {}
    ranges: dict[str, tuple[int, int]] = {}
    for name, col_type in column_types.items():
        if isinstance(col_type, sqltypes.Integer):
            for cls, bits in int_bits:
                if isinstance(col_type, cls):
                    ranges[name] = (-(2 ** (bits - 1)), 2 ** (bits - 1) - 1)
                    break
        elif (
            not sqlite
            and isinstance(col_type, sqltypes.String)
            and not isinstance(col_type, sqltypes.Text)
        ):
            length = getattr(col_type, "length", None)
            if isinstance(length, int) and length > 0:
                lengths[name] = length
    limits = ValueLimits(dialect, lengths, ranges)
    return limits if limits else None


def reflected_limits(conn: Connection, table: Table) -> ValueLimits | None:
    """DB にある表の実際の列の型から制限を作る(読めなければ config.py の宣言から)。

    作成済みの表は config.py の型を変えても変わらない(実際の列の型で制限される)。
    PostgreSQL は整数を宣言の型に変換して送る(``%s::INTEGER``)ため、列が BIGINT でも
    宣言が int なら 32 ビットに制限される(文字列は長さなしの ``::VARCHAR`` のため
    列の長さだけ)。SQLite は宣言の型だけで決める(64 ビットの上限は列の型ではなく、
    送る値が整数かどうかで決まり、整数になるのは config.py で int と宣言した列の値)。
    """
    dialect = conn.dialect.name
    declared = value_limits(
        {c.name: c.type.dialect_impl(conn.dialect) for c in table.columns}, dialect
    )
    if dialect == "sqlite":
        return declared
    try:
        types = {c["name"]: c["type"] for c in inspect(conn).get_columns(table.name)}
    except Exception as exc:  # noqa: BLE001 - 読めなければ宣言の型で判断する
        logger.debug("列の型を読めませんでした(%s): %s", table.name, exc)
        return declared
    actual = value_limits(types, dialect)
    if dialect != "postgresql" or declared is None:
        return actual
    ranges = dict(actual.ranges) if actual is not None else {}
    for col, (lo, hi) in declared.ranges.items():
        old_lo, old_hi = ranges.get(col, (lo, hi))
        ranges[col] = (max(lo, old_lo), min(hi, old_hi))
    lengths = actual.lengths if actual is not None else {}
    limits = ValueLimits(dialect, lengths, ranges)
    return limits if limits else None


def declared_limits(table: Table, database_url: str) -> ValueLimits | None:
    """接続しないで、config.py の宣言の型と接続先の DB の種類から制限を作る(点検用)。"""
    from sqlalchemy.engine import make_url

    try:
        dialect = make_url(database_url).get_dialect()()
    except Exception:  # noqa: BLE001 - 解釈できない URL は別の点検が報告する
        return None
    types = {c.name: c.type.dialect_impl(dialect) for c in table.columns}
    return value_limits(types, dialect.name)
