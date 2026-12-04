"""API レスポンス用 Pydantic スキーマ。

レコード本体はテーブルが動的なので ``dict[str, Any]`` だが、エンベロープは
型で固定し、OpenAPI に反映させる。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

#: ``?limit=`` / ``?offset=`` の上限。SQLite・PostgreSQL(bigint)が LIMIT・OFFSET に
#: 受け付けるのは符号付き 64 ビットの整数まで(MySQL は符号なし 64 ビットまで)。
MAX_ROWS = 2**63 - 1


class TableDataResponse(BaseModel):
    table_name: str
    columns: list[str]
    data: list[dict[str, Any]]
    count: int


class RecordResponse(BaseModel):
    success: bool = True
    data: dict[str, Any]


class MessageResponse(BaseModel):
    success: bool = True
    message: str


class ViewDataResponse(BaseModel):
    view_name: str
    title: str
    description: str
    columns: list[str]
    column_labels: dict[str, str] = {}  # 列名 → 表示見出し(単位込み)。フロントが採用
    data: list[dict[str, Any]]
    cell_styles: dict[str, dict[str, Any]]
    alerts: list[dict[str, Any]] = []  # 現在アクティブなアラート(フェーズ1・A)


class SchemaResponse(BaseModel):
    success: bool = True
    tables: dict[str, Any]
