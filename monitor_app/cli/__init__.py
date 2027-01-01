"""CLI の入口(:func:`app`)と、コマンドの一覧(:data:`COMMANDS`)。

v1 と異なり ``startproject`` はアプリ本体をコピーしない。生成するのは
``config.py`` とサンプル CSV だけで、本体はパッケージから参照する。
これにより ``pip install -U monitor-app`` だけで UI・API が更新される。

コマンドは役割ごとのモジュールに、処理の関数と引数を定義する関数(``..._arguments``)を
並べて置く: ``demo``(demo: 準備なしで動くデモ)・``project``(startproject)・
``zero``(serve: 設定ファイルなしの起動)・``server``(runserver)・
``data``(check / import-csv / sync-sources)・``maintenance``(migrate / backup /
restore: データベースの保守)・``deploy``(deploy: 配備用ファイルの生成)。
引数の読み取りとヘルプの表示は ``_args``、設定の読み込みなどの共通処理は ``_common``、
表示(:func:`~monitor_app.cli._errors.echo`)と既知のエラーの短い説明は ``_errors``、
停止のシグナルの扱いは ``_signals`` にまとめる。
"""

from __future__ import annotations

import argparse
import sys
from typing import NoReturn

from .. import __version__
from ._args import did_you_mean, expand_args, new_parser, parse_args
from ._errors import make_streams_safe, run_command
from .agent import mcp, mcp_arguments
from .data import (
    check,
    check_arguments,
    import_csv,
    import_csv_arguments,
    sync_sources,
    sync_sources_arguments,
)
from .demo import demo_arguments, demo_command
from .deploy import deploy_arguments, deploy_command
from .maintenance import (
    backup,
    backup_arguments,
    migrate,
    migrate_arguments,
    restore,
    restore_arguments,
)
from .project import startproject, startproject_arguments
from .server import runserver, runserver_arguments
from .zero import serve, serve_arguments

#: コマンド名 → (処理の関数, 引数を定義する関数)。--help の一覧はこの順
#: (まず試す → 始め方 → 起動 → 点検・取り込み → 保守 → 配備 → エージェントの接続)。
COMMANDS = {
    "demo": (demo_command, demo_arguments),
    "startproject": (startproject, startproject_arguments),
    "serve": (serve, serve_arguments),
    "runserver": (runserver, runserver_arguments),
    "check": (check, check_arguments),
    "import-csv": (import_csv, import_csv_arguments),
    "sync-sources": (sync_sources, sync_sources_arguments),
    "migrate": (migrate, migrate_arguments),
    "backup": (backup, backup_arguments),
    "restore": (restore, restore_arguments),
    "deploy": (deploy_command, deploy_arguments),
    "mcp": (mcp, mcp_arguments),
}


def main_parser(prog_name: str) -> argparse.ArgumentParser:
    """コマンドの前に書く全体のオプションと、ヘルプに出すコマンドの一覧。"""
    parser = new_parser(prog_name, "monitor-app コマンドラインツール")
    parser.usage = "%(prog)s [-h] [--version] [--debug] COMMAND ..."
    parser.add_argument(
        "--version",
        "-V",
        action="version",
        version=f"monitor-app {__version__}",
        help="バージョンを表示して終了する",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="エラー時に詳細なトレースバックを表示する(MONITOR_DEBUG=1 と同じ)",
    )
    # 一覧に出すためだけの引数。コマンド名は _run が読む
    listing = parser.add_argument_group("commands")
    for name, (command, _) in COMMANDS.items():
        summary = (command.__doc__ or "").partition("\n")[0]
        listing.add_argument(name, nargs="?", help=summary)
    return parser


def command_parser(prog_name: str, name: str) -> argparse.ArgumentParser:
    """コマンド ``name`` の引数。説明は処理の関数の docstring。"""
    command, add_arguments = COMMANDS[name]
    parser = new_parser(f"{prog_name} {name}", command.__doc__)
    add_arguments(parser)
    return parser


def _run(args: list[str], prog_name: str) -> None:
    # 全体のオプションはコマンドの前だけ、コマンドのオプションは後ろだけに書ける
    rest = list(args)
    global_options = []
    while rest and rest[0].startswith("-") and rest[0] not in ("-", "--"):
        global_options.append(rest.pop(0))
    parser = main_parser(prog_name)
    debug = parse_args(parser, global_options)["debug"]
    if rest[:1] == ["--"]:
        del rest[0]
    if not rest:
        parser.error("コマンドを指定してください")
    name = rest.pop(0)
    if name not in COMMANDS:
        parser.error(
            f"'{name}' というコマンドはありません{did_you_mean(name, COMMANDS)}"
        )
    command, _ = COMMANDS[name]
    options = parse_args(command_parser(prog_name, name), rest)
    run_command(name, command, options, debug=debug)


def app(args: list[str] | None = None, prog_name: str = "monitor-app") -> NoReturn:
    """``args``(省略時はコマンドラインの引数)のコマンドを実行し、SystemExit で終わる。"""
    make_streams_safe()
    if args is None:
        args = sys.argv[1:]
        if sys.platform == "win32":
            args = expand_args(args)
    try:
        try:
            _run(args, prog_name)
        finally:
            # argparse は書いた内容を flush せず、書き込みの失敗も知らせない
            for stream in (sys.stdout, sys.stderr):
                if stream is not None:
                    stream.flush()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except BrokenPipeError:
        # 読む側が先に終わった(| head など)。Python の終了時の flush でエラーを出さない
        sys.stdout = sys.stderr = None
        raise SystemExit(1) from None
    raise SystemExit(0)


__all__ = ["app"]
