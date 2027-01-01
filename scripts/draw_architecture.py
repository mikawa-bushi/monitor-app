"""docs/architecture.drawio(プログラムの構成図)を作り直す。

図は手で直さず、このファイルの表(MODULES・FLOW)を直してから実行する:

    uv run python scripts/draw_architecture.py

tests/test_architecture_diagram.py が、表が monitor_app/ のモジュールと一致すること、
docs/architecture.drawio がこのスクリプトの出力と同じことを確かめる。
"""

from __future__ import annotations

import sys
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "docs" / "architecture.drawio"

#: 1 ページ目の箱。(見出し, 色, 左上 x, 左上 y, 幅, 列数, [(モジュール, 役割)])
#: モジュールは monitor_app/ からのパス。__init__.py は書かない。
MODULES = [
    (
        "入口(コマンド)",
        "#dae8fc",
        0,
        0,
        560,
        2,
        [
            ("__main__.py", "python -m monitor_app"),
            ("cli/__main__.py", "python -m monitor_app.cli"),
            ("cli/_args.py", "引数の読み取り・--help の表示"),
            ("cli/_errors.py", "コマンドの実行・表示・エラーの説明"),
            ("cli/_common.py", "コマンド共通の確認(接続 URL・パス)"),
            ("cli/_signals.py", "停止のシグナル(SIGTERM など)"),
            ("cli/server.py", "runserver"),
            ("cli/zero.py", "serve(設定なしで起動)"),
            ("cli/demo.py", "demo"),
            ("cli/data.py", "check・import-csv・sync-sources"),
            ("cli/maintenance.py", "migrate・backup・restore"),
            ("cli/project.py", "startproject"),
            ("cli/deploy.py", "deploy"),
            ("cli/agent.py", "mcp(AI エージェントとの中継)"),
        ],
    ),
    (
        "アプリの組み立て",
        "#dae8fc",
        600,
        0,
        560,
        2,
        [
            ("main.py", "FastAPI アプリを作る(create_app)"),
            ("container.py", "サービスと DB をつなぐ・起動と停止"),
            ("logging_conf.py", "ログの書式"),
            ("deploy.py", "systemd・Windows の起動ファイル"),
        ],
    ),
    (
        "HTTP(API と画面)",
        "#d5e8d4",
        0,
        460,
        1160,
        4,
        [
            ("api/deps.py", "app.state の取り出し・認証"),
            ("api/errors.py", "例外を JSON のエラーにする"),
            ("api/schemas.py", "応答の形"),
            ("api/routers/pages.py", "HTML のページ"),
            ("api/routers/views.py", "ビュー・まとめ取得・SSE"),
            ("api/routers/crud.py", "表の読み書き"),
            ("api/routers/ingest.py", "POST /api/ingest"),
            ("api/routers/uploads.py", "CSV のアップロード"),
            ("api/routers/alerts.py", "アラート"),
            ("api/routers/audit.py", "変更履歴"),
            ("api/routers/settings.py", "画面での設定の編集"),
            ("api/routers/auth.py", "ログイン(セッション)"),
            ("api/routers/meta.py", "表の一覧・KPI・ヘルスチェック"),
            ("api/routers/mcp.py", "AI エージェントの入口(MCP)"),
            ("web/serving.py", "テンプレート・静的ファイル・圧縮"),
            ("web/api_docs.py", "/docs・/redoc"),
        ],
    ),
    (
        "サービス: 取り込み",
        "#fff2cc",
        0,
        760,
        560,
        2,
        [
            ("services/ingest_watcher.py", "フォルダ・sources の監視"),
            ("services/importer.py", "CSV の一括取り込み"),
            ("services/csv_tail.py", "CSV の追記分の取り込み"),
            ("services/csv_reading.py", "CSV の読み方の規則"),
            ("services/csv_encoding.py", "CSV の文字コード"),
            ("services/csv_inspect.py", "CSV の点検(check --data)"),
            ("services/connectors.py", "sources(sqlite・jsonl・json)"),
            ("services/rows.py", "外部の値を列の型へ"),
            ("services/coercion.py", "値の変換(日時・数値など)"),
            ("services/value_limits.py", "DB の列が受け付ける範囲"),
        ],
    ),
    (
        "サービス: 表示・アラート・管理",
        "#fff2cc",
        600,
        760,
        560,
        2,
        [
            ("services/view_service.py", "ビューの SQL を実行"),
            ("services/view_cache.py", "ビュー結果の共有キャッシュ"),
            ("services/kpi_service.py", "KPI カード"),
            ("services/agent_tools.py", "AI エージェントが使うツール"),
            ("services/data_query.py", "絞り込みと集計"),
            ("services/crud_service.py", "表の読み書きの規則"),
            ("services/alert_service.py", "アラートの判定"),
            ("services/alert_scheduler.py", "アラートの定期評価"),
            ("services/notifiers/base.py", "通知の基底・console"),
            ("services/notifiers/email.py", "メール通知"),
            ("services/notifiers/webhook.py", "Webhook 通知"),
            ("services/audit_service.py", "変更履歴"),
            ("services/settings_service.py", "画面での設定の編集"),
            ("services/periodic.py", "定期タスクの土台"),
            ("services/backup_task.py", "定期バックアップ"),
            ("services/retention.py", "古い行の削除"),
        ],
    ),
    (
        "データベース",
        "#f8cecc",
        0,
        1270,
        1160,
        4,
        [
            ("db/engine.py", "エンジン・接続 URL"),
            ("db/registry.py", "config.py の表 → Table"),
            ("db/repository.py", "表の CRUD"),
            ("db/bulk.py", "一括 INSERT"),
            ("db/types.py", "datetime の保存形式"),
            ("db/gate.py", "SQLite の読み出しの直列化"),
            ("db/running.py", "同時に実行する SQL の上限"),
            ("db/errors.py", "DB の例外の分類"),
            ("db/schema.py", "表定義のずれ"),
            ("db/change_token.py", "データの変更の検知"),
            ("db/ingest_state.py", "取り込みの続きの位置"),
            ("db/settings_store.py", "画面で変えた設定"),
            ("db/backup.py", "バックアップ・復元"),
        ],
    ),
    (
        "設定と共通部品(どの層からも使う)",
        "#e1d5e7",
        1200,
        0,
        300,
        1,
        [
            ("settings/runtime.py", "環境変数 MONITOR_*"),
            ("settings/envfile.py", ".env を読む"),
            ("settings/declarative.py", "config.py の形"),
            ("settings/loader.py", "config.py を読む"),
            ("settings/overrides.py", "画面の設定を重ねる"),
            ("settings/layout.py", "ダッシュボードの並び"),
            ("settings/infer.py", "CSV から設定を推測"),
            ("checks.py", "点検(monitor-app check)"),
            ("security.py", "API キー・公開範囲"),
            ("exceptions.py", "アプリの例外"),
            ("cancel.py", "処理の打ち切り"),
        ],
    ),
    (
        "利用者向けの同梱物",
        "#f5f5f5",
        1200,
        760,
        300,
        1,
        [
            ("integrations/procdiag.py", "procdiag のプリセット"),
            ("integrations/netdiag.py", "netdiag のプリセット"),
            ("integrations/network_checker.py", "network-checker のプリセット"),
            ("scaffold/config.py", "startproject の config.py"),
            ("demo/simulation.py", "デモの入出庫"),
            ("demo/warehouse/config.py", "デモの config.py"),
        ],
    ),
]

#: 1 ページ目の矢印(見出し → 見出し, 文言)。
LAYER_EDGES = [
    ("入口(コマンド)", "アプリの組み立て", "runserver・serve・demo"),
    ("入口(コマンド)", "サービス: 取り込み", "import-csv・sync-sources"),
    ("入口(コマンド)", "データベース", "migrate・backup・restore"),
    ("アプリの組み立て", "HTTP(API と画面)", "ルーターを登録"),
    ("アプリの組み立て", "サービス: 表示・アラート・管理", "作って app.state へ"),
    ("HTTP(API と画面)", "サービス: 取り込み", "アップロード"),
    ("HTTP(API と画面)", "サービス: 表示・アラート・管理", ""),
    ("サービス: 取り込み", "データベース", ""),
    ("サービス: 表示・アラート・管理", "データベース", ""),
]

#: 2 ページ目(データの流れ)の箱。(id, 文言, 色, x, y)
FLOW = [
    ("in_csv", "CSV フォルダ\n(MONITOR_INGEST_WATCH)", "#f5f5f5", 0, 0),
    ("in_upload", "画面からのアップロード\nPOST /api/upload", "#f5f5f5", 0, 100),
    ("in_api", "API で送る\nPOST /api/tables・/api/ingest", "#f5f5f5", 0, 200),
    ("in_src", "外部ツールの出力\nsources(sqlite・jsonl・json)", "#f5f5f5", 0, 300),
    ("in_cli", "コマンド\nimport-csv・sync-sources", "#f5f5f5", 0, 400),
    ("watcher", "ingest_watcher\n(定期的に見に行く)", "#fff2cc", 300, 0),
    ("importer", "importer・csv_tail\n(CSV を読む)", "#fff2cc", 300, 100),
    ("crud", "crud_service\n(型の確認・変更履歴)", "#fff2cc", 300, 200),
    ("connectors", "connectors\n(ソースを読む)", "#fff2cc", 300, 300),
    (
        "rows",
        "rows・coercion・value_limits\n(値を列の型へ・範囲の確認)",
        "#fff2cc",
        600,
        200,
    ),
    ("db", "データベース\nSQLite・PostgreSQL・MySQL", "#f8cecc", 900, 200),
    ("view", "view_service・view_cache\n(ビューの SQL)", "#fff2cc", 1200, 100),
    ("kpi", "kpi_service\n(KPI カード)", "#fff2cc", 1200, 0),
    ("alert", "alert_scheduler・alert_service\n(アラートの判定)", "#fff2cc", 1200, 300),
    ("notify", "notifiers\n(console・メール・Webhook)", "#fff2cc", 1500, 400),
    (
        "routers",
        "views・meta・alerts・pages\nルーター(JSON・SSE・HTML)",
        "#d5e8d4",
        1500,
        100,
    ),
    ("browser", "ブラウザ\n(ダッシュボード・大型表示)", "#dae8fc", 1800, 100),
    ("people", "担当者\n(メール・チャット)", "#dae8fc", 1800, 400),
]

FLOW_EDGES = [
    ("in_csv", "watcher", ""),
    ("watcher", "importer", ""),
    ("watcher", "connectors", "sources も"),
    ("in_upload", "importer", ""),
    ("in_api", "crud", ""),
    ("in_src", "connectors", ""),
    ("in_cli", "importer", "import-csv"),
    ("in_cli", "connectors", "sync-sources"),
    ("importer", "rows", ""),
    ("crud", "rows", ""),
    ("connectors", "rows", ""),
    ("rows", "db", "1 行ずつ確かめて保存"),
    ("db", "view", ""),
    ("db", "kpi", ""),
    ("view", "alert", ""),
    ("view", "routers", ""),
    ("kpi", "routers", ""),
    ("alert", "routers", "アラート"),
    ("alert", "notify", ""),
    ("routers", "browser", ""),
    ("notify", "people", ""),
]

CELL_HEIGHT = 44
HEADER = 30
PAD = 10
FLOW_SIZE = (230, 60)


def _box_height(count: int, columns: int) -> int:
    rows = -(-count // columns)
    return HEADER + rows * (CELL_HEIGHT + PAD) + PAD


def _cell(cid: str, value: str, style: str, x, y, w, h, parent: str = "1") -> str:
    return (
        f'<mxCell id="{cid}" value="{escape(value, {chr(34): "&quot;"})}" '
        f'style="{style}" vertex="1" parent="{parent}">'
        f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>'
    )


def _edge(cid: str, source: str, target: str, label: str) -> str:
    style = (
        "edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow=block;"
        "strokeColor=#666666;fontSize=11;labelBackgroundColor=#ffffff;"
    )
    return (
        f'<mxCell id="{cid}" value="{escape(label)}" style="{style}" edge="1" '
        f'parent="1" source="{source}" target="{target}">'
        f'<mxGeometry relative="1" as="geometry"/></mxCell>'
    )


def _layers_page() -> list[str]:
    cells = []
    ids = {}
    for n, (title, color, x, y, width, columns, modules) in enumerate(MODULES):
        gid = f"layer{n}"
        ids[title] = gid
        style = (
            f"rounded=1;arcSize=4;html=1;whiteSpace=wrap;fillColor={color};"
            "strokeColor=#999999;verticalAlign=top;align=left;spacingLeft=10;"
            "fontStyle=1;fontSize=14;container=1;collapsible=0;"
        )
        height = _box_height(len(modules), columns)
        cells.append(_cell(gid, title, style, x, y, width, height))
        cell_w = (width - PAD * (columns + 1)) // columns
        for i, (path, role) in enumerate(modules):
            col, row = i % columns, i // columns
            text = f"<b>{escape(path)}</b><br>{escape(role)}"
            cells.append(
                _cell(
                    f"{gid}m{i}",
                    text,
                    "rounded=1;html=1;whiteSpace=wrap;fillColor=#ffffff;"
                    "strokeColor=#bbbbbb;fontSize=11;align=left;spacingLeft=6;",
                    PAD + col * (cell_w + PAD),
                    HEADER + row * (CELL_HEIGHT + PAD),
                    cell_w,
                    CELL_HEIGHT,
                    parent=gid,
                )
            )
    for n, (source, target, label) in enumerate(LAYER_EDGES):
        cells.append(_edge(f"edge{n}", ids[source], ids[target], label))
    return cells


def _flow_page() -> list[str]:
    width, height = FLOW_SIZE
    cells = [
        _cell(
            fid,
            text.replace("\n", "<br>"),
            f"rounded=1;html=1;whiteSpace=wrap;fillColor={color};strokeColor=#999999;"
            "fontSize=12;",
            x,
            y,
            width,
            height,
        )
        for fid, text, color, x, y in FLOW
    ]
    for n, (source, target, label) in enumerate(FLOW_EDGES):
        cells.append(_edge(f"flow{n}", source, target, label))
    return cells


def _page(pid: str, name: str, cells: list[str]) -> str:
    body = "\n".join(cells)
    return (
        f'  <diagram id="{pid}" name="{name}">\n'
        '    <mxGraphModel grid="1" gridSize="10" page="0" math="0" shadow="0">\n'
        '      <root><mxCell id="0"/><mxCell id="1" parent="0"/>\n'
        f"{body}\n"
        "      </root>\n    </mxGraphModel>\n  </diagram>\n"
    )


def render() -> str:
    return (
        '<mxfile host="monitor-app" type="device">\n'
        + _page("layers", "モジュールの構成", _layers_page())
        + _page("flow", "データの流れ", _flow_page())
        + "</mxfile>\n"
    )


def main() -> int:
    OUTPUT.write_text(render(), encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
