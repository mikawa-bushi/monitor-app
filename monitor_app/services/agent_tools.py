"""AI エージェントが使えるツール(読み取りだけ)。MCP の :mod:`~monitor_app.api.routers.mcp` が公開する。

ここには HTTP も JSON-RPC も書かない。ツールを足すときは :data:`TOOLS` に加える。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Table, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from ..db import errors as db_errors
from ..db.schema import mismatched_types
from ..exceptions import DatabaseUnavailableError, QueryExecutionError
from . import data_query
from .data_query import DataQuery, QueryError, Result
from .view_service import dumps, no_answer

if TYPE_CHECKING:
    from ..container import Services

#: 終わらない読み取りを待つ上限(秒)。多くのクライアントが 60 秒であきらめる前に、理由を返す。
READ_WAIT = 50.0
#: 1 回に返す行の JSON のバイト数の目安(エージェントが一度に読める量に収める)。
MAX_ROWS_BYTES = 100_000


class ToolError(Exception):
    """ツールを実行できない理由。エージェントが読んで、次にどうするかを決める文にする。"""


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadDataArguments(DataQuery):
    kind: Literal["table", "view"] = Field(
        description="table は元の表(全部の行)、view は画面に出しているビュー"
    )
    name: str = Field(description="表かビューの名前(list_data の name)")


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    arguments: type[BaseModel]
    run: Callable[[Services, Any], dict[str, Any]]


def _list_data(services: Services, _: NoArguments) -> dict[str, Any]:
    config = services.config
    return {
        "now": datetime.now().isoformat(" ", "minutes"),
        "tables": [
            {
                "name": name,
                "columns": {col: table.column_type(col) for col in table.column_names},
                "primary_key": table.primary_key,
            }
            for name, table in config.tables.items()
        ],
        "views": [
            {
                "name": name,
                "title": view.title or name,
                "description": view.description,
                "group": view.group,
                "labels": view.labels,
                "max_rows": view.max_rows,
                "chart": view.chart and view.chart.model_dump(exclude_none=True),
            }
            for name, view in config.views.items()
        ],
    }


def _unknown(kind: str, name: str, known: Any) -> ToolError:
    names = "、".join(known) or "(なし)"
    return ToolError(f"{kind} '{name}' はありません。使える {kind}: {names}")


def _read_view(services: Services, args: ReadDataArguments) -> Result:
    deadline = time.monotonic() + READ_WAIT
    found = services.view_service.get_snapshots(
        {args.name: None}, READ_WAIT, retry=True
    )
    snapshot = found.get(args.name)
    if snapshot is None:
        raise _unknown("view", args.name, services.config.views)
    if isinstance(snapshot, Exception):
        raise snapshot
    left = deadline - time.monotonic()
    try:
        return data_query.run_on_rows(
            snapshot.payload["columns"], snapshot.rows, args, left
        )
    except TimeoutError:
        raise no_answer(args.name, READ_WAIT) from None
    except SQLAlchemyError as exc:  # 合計が 64 ビットを超えるなど
        raise QueryExecutionError(f"ビュー '{args.name}' の集計に失敗しました") from exc


def _check_types(conn: Connection, table: Table, used: set[str]) -> None:
    """データベースの型が config.py と違う列を、比べたり集計したりしない。

    数を文字で持つ列では、9 が 100 より大きいことになる。
    """
    for name, (expected, actual) in mismatched_types(conn, table).items():
        if name in used:
            raise QueryError(
                f"列 '{name}' は、config.py では {expected}、データベースでは {actual} "
                "なので、正しく比べられません。条件・並べ替え・集計には使わないでください"
                "(直し方は monitor-app migrate で分かります)"
            )


def _read_table(services: Services, args: ReadDataArguments) -> Result:
    definition = services.config.tables.get(args.name)
    if definition is None:
        raise _unknown("table", args.name, services.config.tables)
    source = data_query.table_source(
        services.registry.get(args.name),
        {name: definition.column_type(name) for name in definition.column_names},
        definition.primary_key,
    )
    label = f"表 '{args.name}'"
    key = ("read_data", args.name, args.model_dump_json())

    def compute() -> Result:
        try:
            with services.db.readonly() as conn:
                _check_types(conn, source.table, data_query.used_columns(args))
                if services.db.dialect == "postgresql":  # 日時を文字にする形を決める
                    conn.execute(text("SET LOCAL datestyle TO ISO"))
                return data_query.run(conn, source, args)
        except SQLAlchemyError as exc:
            if db_errors.classify(exc) == db_errors.BUSY:
                raise DatabaseUnavailableError(
                    "データベースに接続できないか、ロックの待ち時間が切れました"
                ) from exc
            raise QueryExecutionError(f"{label} を読めませんでした") from exc

    def turn() -> AbstractContextManager[None]:
        return services.db.running.turn(key, label)

    flight = services.view_cache.begin(
        key, compute, cacheable=lambda _result: False, turn=turn
    )
    if not flight.done.wait(READ_WAIT):
        raise QueryExecutionError(f"{label}: {READ_WAIT:g} 秒たっても応答がありません")
    return flight.outcome()


def _read_data(services: Services, args: ReadDataArguments) -> dict[str, Any]:
    try:
        result = (_read_table if args.kind == "table" else _read_view)(services, args)
    except QueryError as exc:
        raise ToolError(str(exc)) from None
    rows: list[dict[str, Any]] = []
    size = 0
    for values in result.rows:
        row = dict(zip(result.columns, values))
        size += len(dumps(row))
        if rows and size > MAX_ROWS_BYTES:
            break
        rows.append(row)
    notes = list(result.notes)
    view = services.config.views.get(args.name) if args.kind == "view" else None
    answer: dict[str, Any] = {
        "columns": result.columns,
        "total": result.total,
        "rows": rows,
    }
    end = args.offset + len(rows)
    if rows and end < result.total:
        answer["next_offset"] = end
    if view is not None and view.max_rows is not None:
        notes.append(f"このビューは、先頭の {view.max_rows} 行だけが対象です(max_rows)")
    if notes:
        answer["notes"] = notes
    return answer


def _list_alerts(services: Services, _: NoArguments) -> dict[str, Any]:
    config = services.config
    return {
        "alerts": services.alert_engine.active_alerts(),
        "rules": [
            {
                "view": rule.view,
                "column": rule.column,
                "op": rule.op,
                "value": rule.value,
                "level": rule.level,
                "text": rule.describe(
                    config.views[rule.view].labels.get(rule.column, "")
                ),
            }
            for rule in config.alerts
            if rule.enabled
        ],
    }


def _get_kpis(services: Services, _: NoArguments) -> dict[str, Any]:
    return {"kpis": services.kpi_service.evaluate_all()}


#: ツールの名前 → ツール。
TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in (
        Tool(
            "list_data",
            "データの一覧",
            "読めるデータの一覧と、今の日時(now)。tables は元の表で、列の名前と型が分かる。"
            "views は画面に出しているビューで、列の見出し(labels)とグラフの設定(chart)を持つ。"
            "chart の ucl は上限、lcl は下限、target は目標で、正常な値の目安になる。",
            NoArguments,
            _list_data,
        ),
        Tool(
            "read_data",
            "データを読む",
            "表かビューの行を、絞り込み・並べ替え・集計して返す。数える・合計する・平均や最大を"
            "求めるときは、行を読んで自分で計算せず、where・group_by・aggregates を使う。"
            "ビューは、画面のために行を減らしていることがある(新しい行だけ、max_rows まで)。"
            "全部の行を調べるときは kind を table にする。"
            "total は当てはまる行(集計ではまとまり)の数。続きがあるときは next_offset が付く。notes は答えの読み方の注意。"
            "空の値(null と空の文字)は、null と比べる条件のほかには当てはまらず、count(列) にも入らない。日時は 2026-12-10 か "
            "2026-12-10 15:30 と書き、ある日の分は、その日以上(>=)で次の日より小さい(<)"
            "とする。",
            ReadDataArguments,
            _read_data,
        ),
        Tool(
            "list_alerts",
            "アラート",
            "発生中のアラート(alerts)と、見張っている条件(rules)を返す。count は条件に"
            "当てはまる行数。どの行かは、rules の view・column・op・value を read_data の "
            "where に渡すと分かる。column が空のものは、データを取れないなどで確かめられない"
            "条件があるという知らせで、count はその条件の数。rules が空なら、何も見張っていない。",
            NoArguments,
            _list_alerts,
        ),
        Tool(
            "get_kpis",
            "KPI",
            "KPI の今の値・目標・状態を返す。status は good(達成)・bad(未達)・"
            "neutral(目標か値がない)。failed が true なら、値を取れなかった。",
            NoArguments,
            _get_kpis,
        ),
    )
}
