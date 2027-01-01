"""絞り込み・集計・並べ替え(AI エージェントの ``read_data`` が使う)。

条件は :class:`DataQuery` の形だけを受け付け、SQLAlchemy の式で組み立てる(SQL は受け取らない)。
表はデータベースで、ビューは計算済みの行をメモリ上の SQLite に移して、同じ組み立てで調べる。
"""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt
from sqlalchemy import (
    Column,
    Double,
    Integer,
    MetaData,
    String,
    Table,
    cast,
    create_engine,
    false,
    func,
    insert,
    literal,
    literal_column,
    null,
    or_,
    select,
)
from sqlalchemy.engine import Connection
from sqlalchemy.sql import ColumnElement, Select

from ..settings.declarative import ColumnType
from .coercion import CoercionError, coerce, parse_datetime

Scalar = StrictBool | StrictInt | StrictFloat | str

#: 区切りの名前 → ``2026-12-10 15:36:00`` の先頭から残す文字数。
_PERIODS = {"year": 4, "month": 7, "day": 10, "hour": 13, "minute": 16}
_COMPARE = {
    "==": "__eq__",
    "!=": "__ne__",
    "<": "__lt__",
    "<=": "__le__",
    ">": "__gt__",
    ">=": "__ge__",
}
#: 64 ビットの整数に入る範囲。超える数は小数として比べる。
_MAX_INT = 2**63
#: 文字で書いた数。先頭に 0 のある番号(``007``)は、数とみなさない。
_NUMBER_RE = re.compile(r"-?(?:0|[1-9]\d{0,18})(?:\.\d+)?")
#: 文字で書いた日付・日時。
_MOMENT_RE = re.compile(r"\d{4}([-/])\d{1,2}\1\d{1,2}(?:[T ].*)?")
#: ビューの行をメモリに移すのは、1 度に 1 つだけにする(同時だと、何倍も遅く、メモリも使う)。
_loading = threading.Lock()


class QueryError(Exception):
    """条件の誤り。エージェントが読んで直せる文にする。"""


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Condition(_Part):
    """条件 1 つ。"""

    column: str
    op: Literal["==", "!=", "<", "<=", ">", ">=", "contains", "in"] = Field(
        description="contains は文字を含む。in は value のリストのどれかと同じ"
    )
    value: Scalar | Annotated[list[Scalar], Field(max_length=200)] | None = Field(
        None, description="比べる値。null は空の値(空の文字も含む。== と != だけ)"
    )
    other_column: str | None = Field(
        None, description="value の代わりに、同じ行の別の列と比べるときの列名"
    )


class Group(_Part):
    """まとめる単位。"""

    column: str
    period: Literal["year", "month", "day", "hour", "minute"] | None = Field(
        None, description="日付・日時の列を、この単位に丸めてまとめる"
    )


class Aggregate(_Part):
    """集計 1 つ。"""

    fn: Literal["count", "sum", "avg", "min", "max"]
    column: str | None = Field(
        None, description="count では省ける(行数。書くと、空でない値の数)"
    )


class DataQuery(_Part):
    columns: list[str] = Field(
        default=[],
        max_length=100,
        description="返す列。省くと全部(集計のときは要らない)",
    )
    where: list[Condition] = Field(
        default=[], max_length=20, description="条件。全部に当てはまる行だけを使う"
    )
    group_by: list[Group] = Field(
        default=[], max_length=5, description="この列の値ごとに集計する"
    )
    aggregates: list[Aggregate] = Field(
        default=[],
        max_length=20,
        description="集計。結果の列名は count、avg(温度) のようになる",
    )
    order_by: str | None = Field(
        None,
        description="並べ替える列。集計のときは、結果の列名(count、avg(温度) など)",
    )
    descending: bool = Field(False, description="大きい順・新しい順にする")
    limit: int = Field(50, ge=1, le=500, description="返す最大行数")
    offset: int = Field(
        0, ge=0, le=10**15, description="飛ばす行数。続きは前回の next_offset を渡す"
    )


@dataclass(frozen=True)
class SourceColumn:
    """列 1 つ。文字の列の空の文字は、値が無いもの(NULL)として扱う(CSV の空欄)。

    数を文字で持つビューの列では、``same`` と ``scale`` が違う。

    文字のまま大小を比べると 9 が 100 より大きくなり、数に直して同じかを比べると長い番号が
    丸められたり、1.1 と 1.10 が同じになったりする。
    """

    #: 同じかどうかと、まとめるときに使う。
    same: ColumnElement
    #: 大小・並べ替え・合計に使う。
    scale: ColumnElement
    #: ``scale`` の種類。None は、値が 1 つもなくて分からない。
    logical: ColumnType | None
    #: 元のままの値(表の行を返すときと、``contains`` で使う)。
    raw: ColumnElement
    #: 文字の列を数として読んだもの(読めない値は空)。表には無い。
    number: ColumnElement | None = None
    #: ``number`` で読めなかった値の数。
    unread: int = 0

    @property
    def as_text(self) -> bool:
        """同じかどうかを、文字で比べる列か。"""
        return isinstance(self.same.type, String) and self.logical in (
            "str",
            "int",
            "float",
        )


@dataclass(frozen=True)
class Source:
    """調べる先。``key`` は、行を 1 つに決める列(ページの順序がぶれないようにする)。"""

    table: Table
    columns: Mapping[str, SourceColumn]
    key: Column

    def column(self, name: str) -> SourceColumn:
        if name not in self.columns:
            known = "、".join(self.columns)
            raise QueryError(f"列 '{name}' はありません。使える列: {known}")
        return self.columns[name]


@dataclass(frozen=True)
class Result:
    columns: list[str]
    rows: list[tuple]
    total: int
    #: 答えの読み方の注意。
    notes: list[str]


def table_source(table: Table, types: Mapping[str, ColumnType], key: str) -> Source:
    columns = {}
    for name, column in table.c.items():
        value: ColumnElement = column
        if types[name] == "str":
            value = func.nullif(column, literal_column("''"), type_=column.type)
        columns[name] = SourceColumn(value, value, types[name], column)
    return Source(table, columns, table.c[key])


def run(conn: Connection, source: Source, query: DataQuery) -> Result:
    """``query`` を実行する。"""
    names, statement, order = _build(source, query)
    page = statement.order_by(*order).limit(query.limit).offset(query.offset)
    rows = [tuple(map(_plain, row)) for row in conn.execute(page)]
    total = conn.scalar(select(func.count()).select_from(statement.subquery()))
    return Result(names, rows, total or 0, _notes(source, query))


def run_on_rows(
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    query: DataQuery,
    timeout: float,
) -> Result:
    """計算済みの行に ``query`` を実行する。集計しないときは、元の値のまま返す。

    ほかの呼び出しを待って ``timeout`` 秒たったら :class:`TimeoutError`。
    """
    if not _loading.acquire(timeout=max(timeout, 0)):
        raise TimeoutError
    try:
        return _run_on_rows(list(dict.fromkeys(columns)), rows, query)
    finally:
        _loading.release()


def _run_on_rows(
    names: list[str], rows: Sequence[Mapping[str, Any]], query: DataQuery
) -> Result:
    engine = create_engine("sqlite://")
    try:
        with engine.connect() as conn:
            source = _load(conn, names, rows, query)
            if query.group_by or query.aggregates:
                return run(conn, source, query)
            shown = query.columns or names
            for name in shown:
                source.column(name)
            # 番号だけを求めて、元の行を返す(Decimal や日時の書き方を変えないため)
            number = SourceColumn(source.key, source.key, "int", source.key)
            picked = run(
                conn,
                replace(source, columns={**source.columns, "": number}),
                query.model_copy(update={"columns": [""]}),
            )
            found = [tuple(rows[n].get(name) for name in shown) for (n,) in picked.rows]
            return Result(shown, found, picked.total, picked.notes)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 組み立て
# ---------------------------------------------------------------------------
def _build(
    source: Source, query: DataQuery
) -> tuple[list[str], Select, list[ColumnElement]]:
    """(結果の列名, SELECT 文, 並べ方)。"""
    where = [_condition(source, item) for item in query.where]
    if query.group_by or query.aggregates:
        if not {item.column for item in query.group_by}.issuperset(query.columns):
            raise QueryError(
                "集計のときは、columns に書いた列も group_by か aggregates に書いてください"
            )
        groups = dict(_group(source, item) for item in query.group_by)
        aggregates = query.aggregates or [Aggregate(fn="count")]
        outputs = groups | dict(_aggregate(source, item) for item in aggregates)
        inner = _select(source, outputs).where(*where).group_by(*groups.values())
        # 集計した結果を並べる(MySQL は、GROUP BY の式を使った並べ方を断ることがある)
        result = inner.subquery()
        sortable = dict(zip(outputs, result.c))
        statement = select(result)
        order = [part for name in groups for part in _sorted(sortable[name])]
    else:
        outputs = {
            name: source.column(name).raw for name in query.columns or source.columns
        }
        sortable = {name: column.scale for name, column in source.columns.items()}
        statement = _select(source, outputs).where(*where)
        order = [source.key]
    if query.order_by is not None:
        if query.order_by not in sortable:
            known = "、".join(filter(None, sortable))
            raise QueryError(
                f"order_by の '{query.order_by}' はありません。使える列: {known}"
            )
        order = [*_sorted(sortable[query.order_by], query.descending), *order]
    return list(outputs), statement, order


def _select(source: Source, outputs: Mapping[str, ColumnElement]) -> Select:
    # 結果の列名は SQL に書かない(長さや文字の制限が、データベースごとに違う)
    labelled = [item.label(f"c{i}") for i, item in enumerate(outputs.values())]
    return select(*labelled).select_from(source.table)


def _sorted(column: ColumnElement, descending: bool = False) -> list[ColumnElement]:
    """空の値を最後にする並べ方(既定では、データベースごとに違う)。"""
    return [column.is_(None), column.desc() if descending else column.asc()]


def _group(source: Source, item: Group) -> tuple[str, ColumnElement]:
    column = source.column(item.column)
    if item.period is None:
        return item.column, column.same
    if column.logical not in ("date", "datetime", None):
        raise QueryError(
            f"列 '{item.column}' は日付・日時ではないので、period は使えません"
        )
    # 数を SQL に直接書く(パラメータにすると、PostgreSQL が SELECT と GROUP BY を別の式とみなす)
    size = literal_column(str(_PERIODS[item.period]))
    text = func.substr(cast(column.scale, String), literal_column("1"), size)
    return f"{item.column}({item.period})", text


def _aggregate(source: Source, item: Aggregate) -> tuple[str, ColumnElement]:
    if item.column is None:
        if item.fn != "count":
            raise QueryError(f"{item.fn} には column が必要です")
        return "count", func.count()
    column = source.column(item.column)
    if item.fn in ("sum", "avg") and column.logical not in ("int", "float", None):
        raise QueryError(
            f"列 '{item.column}' は数値ではないか、数値でない値が混ざっているので、"
            f"{item.fn} を計算できません"
        )
    if column.logical == "bool" and item.fn != "count":
        raise QueryError(f"列 '{item.column}' は真偽値なので、count だけが使えます")
    return f"{item.fn}({item.column})", getattr(func, item.fn)(column.scale)


def _condition(source: Source, item: Condition) -> ColumnElement:
    column = source.column(item.column)
    if item.other_column is not None:
        return _compare_columns(source, item, item.other_column)
    if "value" not in item.model_fields_set:
        raise QueryError("条件には value か other_column が必要です")
    value = item.value
    if item.op == "in":
        if not isinstance(value, list):
            raise QueryError("in の value はリストにしてください")
        return or_(false(), *(_compare(item.column, column, "==", v) for v in value))
    if isinstance(value, list):
        raise QueryError(
            f"{item.op} の value は 1 つにしてください(リストは in で使えます)"
        )
    if item.op == "contains":
        if not isinstance(value, str) or value == "":
            raise QueryError("contains の value は、1 文字以上の文字にしてください")
        return cast(column.raw, String).icontains(_clean(value), autoescape=True)
    if value is None or (value == "" and item.op in ("==", "!=")):
        if item.op == "==":
            return column.same.is_(None)
        if item.op == "!=":
            return column.same.is_not(None)
        raise QueryError("null は == と != だけで使えます")
    return _compare(item.column, column, item.op, value)


def _compare_columns(source: Source, item: Condition, other_name: str) -> ColumnElement:
    column, other = source.column(item.column), source.column(other_name)
    if item.op not in _COMPARE or item.value is not None:
        raise QueryError(
            "other_column は、value を書かず、== != < <= > >= のどれかで使ってください"
        )
    if item.op in ("==", "!=") and column.as_text and other.as_text:
        return getattr(column.same, _COMPARE[item.op])(other.same)
    # 日付と日時も比べない(SQLite では文字の比較になり、同じ日の 0 時が合わない)
    kinds = {
        "数値" if kind in ("int", "float") else kind
        for kind in (column.logical, other.logical)
    } - {None}
    if len(kinds) > 1:
        raise QueryError(
            f"列 '{item.column}' と '{other_name}' は、種類が違うので比べられません"
        )
    return getattr(column.scale, _COMPARE[item.op])(other.scale)


def _compare(name: str, column: SourceColumn, op: str, value: Scalar) -> ColumnElement:
    """列と値を比べる式。値は、列の種類に合わせる。"""
    if column.logical is None:
        return false()  # 空の値は、どの値とも比べられない
    target, logical = column.scale, column.logical
    # 小数では区別できない長い番号も、文字で比べる
    exact = isinstance(value, str) or (isinstance(value, int) and abs(value) >= 2**53)
    if exact and column.as_text and op in ("==", "!="):
        target, logical, value = column.same, "str", str(value)
    if logical == "str" and isinstance(value, bool):
        raise QueryError(f"列 '{name}' は文字なので、真偽値とは比べられません")
    if logical == "str" and not isinstance(value, str):
        if column.number is not None:  # 文字の中の、数と読める値だけを比べる
            target, logical = column.number, "float"
        elif op not in ("==", "!="):
            raise QueryError(f"列 '{name}' は文字なので、数との大小を比べられません")
    try:
        converted = _converted(value, logical)
    except CoercionError as exc:
        raise QueryError(f"列 '{name}'({logical}): {exc}") from None
    if isinstance(target.type, String):  # ビューの日時は、文字で持っている
        if isinstance(converted, datetime):
            converted = converted.isoformat(" ")
        elif isinstance(converted, date):
            converted = converted.isoformat()
    # 整数の列の型を付けると、80.5 が丸められる
    kind = None if isinstance(converted, (int, float)) else target.type
    if isinstance(converted, float):
        kind = Double()
    return getattr(target, _COMPARE[op])(literal(converted, kind))


def _converted(value: Scalar, logical: ColumnType) -> Any:
    if logical in ("int", "float"):
        if isinstance(value, bool):  # SQLite のビューの真偽値は、0 と 1 で返る
            value = int(value)
        with suppress(ArithmeticError, ValueError):  # "80.0000" などの文字
            if isinstance(value, str) and Decimal(value) % 1 == 0:
                value = int(Decimal(value))
        if isinstance(value, int) and abs(value) < _MAX_INT:
            return value  # 小数にすると、長い番号が丸められる
        logical = "float"
    if logical == "bool" and value in (0.0, 1.0):  # アラートのしきい値は小数で返る
        value = int(value)
    converted = _clean(coerce(value, logical))
    if converted is None:
        raise CoercionError(f"'{value}' は空の値です(空の行は null で探します)")
    return converted


def _notes(source: Source, query: DataQuery) -> list[str]:
    """答えを読み違えないための注意。"""
    ordered = [item.column for item in query.aggregates if item.fn in ("min", "max")]
    numeric = []
    for item in query.where:
        values = item.value if isinstance(item.value, list) else [item.value]
        if any(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            numeric.append(item.column)
        elif item.op in ("<", "<=", ">", ">="):
            ordered += [item.column, item.other_column]
    textual = {
        name for name, column in source.columns.items() if column.logical == "str"
    }
    if query.group_by or query.aggregates:  # まとめた列は、元の文字のまま並ぶ
        textual |= {
            name
            for name, column in source.columns.items()
            if name == query.order_by and column.same is not column.scale
        }
    notes = [
        f"列 '{name}' は文字なので、大小や順番は文字の順です(9 は 100 より後になる)"
        for name in dict.fromkeys([*ordered, query.order_by])
        if name in textual
    ]
    notes += [
        f"列 '{name}' の、数として読めない {source.columns[name].unread} 個の値は、"
        "数との比較に当てはまりません"
        for name in dict.fromkeys(numeric)
        if source.columns[name].unread and source.columns[name].logical == "str"
    ]
    return notes


def _clean(value: Any) -> Any:
    if isinstance(value, str) and "\0" in value:
        raise QueryError("value に NUL 文字は使えません")  # PostgreSQL が受け付けない
    return value


def _plain(value: Any) -> Any:
    """集計の結果の Decimal を、数値にする(PostgreSQL・MySQL の sum と avg)。"""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


# ---------------------------------------------------------------------------
# ビューの行をメモリ上の SQLite に移す
# ---------------------------------------------------------------------------
def used_columns(query: DataQuery) -> set[str]:
    """条件・集計・並べ替えに出てくる列(結果の列名も混ざる)。"""
    named = [item.column for item in (*query.where, *query.group_by, *query.aggregates)]
    named += [item.other_column for item in query.where]
    return {name for name in (*named, query.order_by) if name is not None}


def _load(
    conn: Connection,
    names: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    query: DataQuery,
) -> Source:
    """条件に出てくる列だけを移す。列名は SQL に書けない文字を含むので、番号にする。"""
    used = used_columns(query)
    searched = {item.column for item in query.where if item.op == "contains"}
    key = Column("n", Integer, primary_key=True)
    stored: list[Column] = [key]
    data: list[Sequence] = [range(len(rows))]

    def store(kind: Any, values: list) -> Column:
        column = Column(f"c{len(stored)}", kind())
        stored.append(column)
        data.append(values)
        return column

    # 使わない列も、名前は知らせる(使える列の一覧に出す)
    columns = dict.fromkeys(names, SourceColumn(key, key, "str", key))
    for name in names:
        if name in used:
            values = [row.get(name) for row in rows]
            column = _view_column(values, store)
            if name in searched and not column.as_text:
                column = replace(column, raw=store(String, _texts(values)))
            columns[name] = column
    table = Table("t", MetaData(), *stored)
    table.create(conn)
    if rows:
        keys = [column.name for column in stored]
        conn.execute(insert(table), [dict(zip(keys, line)) for line in zip(*data)])
    return Source(table, columns, key)


def _view_column(values: list, store: Callable[[Any, list], Column]) -> SourceColumn:
    """ビューの列の種類を、値から決める。混ざっていれば文字とみなす。

    SQLite では、数や日時を文字で持つ列もある。全部が数(日時)と読めれば、大小は
    数(日時)として比べる。``raw`` は、文字の列のほかは仮の値で、要るときに入れ替える。
    """
    values = [None if value == "" else value for value in values]  # CSV の空欄
    present = [value for value in values if value is not None]
    if not present:
        column = store(String, values)
        return SourceColumn(column, column, None, column)
    if all(isinstance(value, bool) for value in present):
        column = store(Integer, values)
        return SourceColumn(column, column, "bool", null())
    if all(isinstance(value, (int, float, Decimal)) for value in present):
        kind, numbers = _numbers(values)
        column = store(Double if kind == "float" else Integer, numbers)
        return SourceColumn(column, column, kind, null())
    with suppress(ValueError):
        moments = [None if value is None else _moment(value) for value in values]
        midnight = " 00:00:00"
        days = all(moment is None or moment.endswith(midnight) for moment in moments)
        if days:
            moments = [moment and moment.removesuffix(midnight) for moment in moments]
        column = store(String, moments)
        return SourceColumn(column, column, "date" if days else "datetime", null())
    texts = _texts(values)
    text = store(String, texts)
    if all(value is None or _NUMBER_RE.fullmatch(value) for value in texts):
        kind, numbers = _numbers(texts)
        column = store(Double if kind == "float" else Integer, numbers)
        return SourceColumn(text, column, kind, text, column)
    read = [_read_number(value) for value in texts]
    unread = sum(a is not None and b is None for a, b in zip(texts, read))
    return SourceColumn(text, text, "str", text, store(Double, read), unread)


def _texts(values: list) -> list[str | None]:
    return [None if value is None else str(value) for value in values]


def _numbers(values: list) -> tuple[ColumnType, list]:
    """全部を整数か、全部を小数にする。"""
    fractions = (
        isinstance(value, float) or (isinstance(value, Decimal) and value % 1 != 0)
        for value in values
    )
    if not any(fractions):
        with suppress(ValueError):  # "1.5" は int() で読めない
            whole = [None if value is None else int(value) for value in values]
            if all(value is None or abs(value) < _MAX_INT for value in whole):
                return "int", whole
    return "float", [None if value is None else float(value) for value in values]


def _read_number(value: str | None) -> float | None:
    """数と読めない値と、nan・inf は None にする。"""
    with suppress(ValueError, TypeError):
        number = float(value)  # type: ignore[arg-type]
        return number if math.isfinite(number) else None
    return None


def _moment(value: Any) -> str:
    """日付・日時を、大小が前後と一致する文字にする。"""
    if isinstance(value, date):  # datetime も含む
        value = value.isoformat()
    if not isinstance(value, str) or not _MOMENT_RE.fullmatch(value):
        raise ValueError(value)
    return parse_datetime(value).isoformat(" ")
