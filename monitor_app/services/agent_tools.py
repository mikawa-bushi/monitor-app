"""AI エージェントが使えるツール(読み取りだけ)。MCP の :mod:`~monitor_app.api.routers.mcp` が公開する。

ここには HTTP も JSON-RPC も書かない。ツールを足すときは :data:`TOOLS` に加える。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from .view_service import dumps

if TYPE_CHECKING:
    from ..container import Services

#: 終わらないビューを待つ上限(秒)。多くのクライアントが 60 秒であきらめる前に、理由を返す。
VIEW_WAIT = 50.0
#: 1 回に返す行の JSON のバイト数の目安(エージェントが一度に読める量に収める)。
MAX_ROWS_BYTES = 100_000


class ToolError(Exception):
    """ツールを実行できない理由。エージェントが読んで、次にどうするかを決める文にする。"""


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReadViewArguments(Arguments):
    view: str = Field(description="ビューの名前(list_views の name)")
    limit: int = Field(50, ge=1, le=500, description="返す最大行数")
    offset: int = Field(
        0, ge=0, description="先頭から飛ばす行数。続きを読むときは前回の next_offset"
    )


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    arguments: type[Arguments]
    run: Callable[[Services, Any], dict[str, Any]]


def _list_views(services: Services, _: Arguments) -> dict[str, Any]:
    return {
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
            for name, view in services.config.views.items()
        ]
    }


def _read_view(services: Services, args: ReadViewArguments) -> dict[str, Any]:
    found = services.view_service.get_snapshots(
        {args.view: None}, VIEW_WAIT, retry=True
    )
    snapshot = found.get(args.view)
    if snapshot is None:
        names = "、".join(services.config.views) or "(なし)"
        raise ToolError(f"そのビューはありません。使えるビュー: {names}")
    if isinstance(snapshot, Exception):
        raise snapshot
    rows: list[dict[str, Any]] = []
    size = 0
    for row in snapshot.rows[args.offset : args.offset + args.limit]:
        size += len(dumps(row))
        if rows and size > MAX_ROWS_BYTES:
            break
        rows.append(row)
    result = {
        "view": args.view,
        "title": snapshot.payload["title"],
        "columns": snapshot.payload["columns"],
        "column_labels": snapshot.payload["column_labels"],
        "total_rows": len(snapshot.rows),
        "offset": args.offset,
        "rows": rows,
    }
    end = args.offset + len(rows)
    if end < len(snapshot.rows):
        result["next_offset"] = end
    return result


def _list_alerts(services: Services, _: Arguments) -> dict[str, Any]:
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


def _get_kpis(services: Services, _: Arguments) -> dict[str, Any]:
    return {"kpis": services.kpi_service.evaluate_all()}


#: ツールの名前 → ツール。
TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in (
        Tool(
            "list_views",
            "ビューの一覧",
            "見られるデータ(ビュー)の一覧。名前・説明・列の見出し(labels)と、グラフの設定"
            "(chart)を返す。chart の ucl は上限、lcl は下限、target は目標で、正常な値の"
            "目安になる。max_rows があるビューは、先頭のその行数だけを見せる。",
            Arguments,
            _list_views,
        ),
        Tool(
            "read_view",
            "ビューのデータ",
            "ビュー 1 つの今のデータ(行)を返す。total_rows はビューの行数"
            "(max_rows で切った後の数)。続きがあるときは next_offset が付くので、それを "
            "offset に渡して読む。読む間にデータが変わると、行が重なったり抜けたりする。",
            ReadViewArguments,
            _read_view,
        ),
        Tool(
            "list_alerts",
            "アラート",
            "発生中のアラート(alerts)と、見張っている条件(rules)を返す。count は条件に"
            "当てはまる行数。column が空のものは、データを取れないなどで確かめられない条件が"
            "あるという知らせで、count はその条件の数。rules が空なら、何も見張っていない。",
            Arguments,
            _list_alerts,
        ),
        Tool(
            "get_kpis",
            "KPI",
            "KPI の今の値・目標・状態を返す。status は good(達成)・bad(未達)・"
            "neutral(目標か値がない)。failed が true なら、値を取れなかった。",
            Arguments,
            _get_kpis,
        ),
    )
}
