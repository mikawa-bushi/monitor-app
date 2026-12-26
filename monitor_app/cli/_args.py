"""コマンドラインの引数の読み取りと ``--help`` の表示。

標準ライブラリの argparse に、足りないものだけを足す。

- 日本語の説明を端末の幅で折り返す(:class:`HelpFormatter`)
- オプションを位置引数の間にも書ける(:func:`parse_args`)
- Windows のシェルが展開しない ``*.csv`` などを展開する(:func:`expand_args`)
"""

from __future__ import annotations

import argparse
import difflib
import glob
import inspect
import os
import re
import unicodedata
from collections.abc import Iterable
from typing import Any

#: 折り返しで分けない単位。英数字の語(オプション名など)か、日本語の 1 文字。
#: 開き括弧は次の文字と、閉じ括弧・句読点・長音は前の文字と離さない。
_UNITS = re.compile(r"[(「]*(?:[!-~]+(?<!\()|\S)[)」>、。・ー]*\s*")


def _columns(text: str) -> int:
    """端末に表示したときの桁数(全角文字は 2 桁)。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "FW" else 1 for ch in text)


class HelpFormatter(argparse.HelpFormatter):
    """日本語の説明を端末の幅で折り返す。

    argparse は全角文字も 1 桁と数え、空白でしか折り返さないため、日本語の行が端末の
    幅を超える。
    """

    def _split_lines(self, text: str, width: int) -> list[str]:
        lines = [""]
        for unit in _UNITS.findall(text):
            if lines[-1] and _columns(lines[-1] + unit.rstrip()) > width:
                lines.append("")
            lines[-1] += unit
        return [line.rstrip() for line in lines]

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        paragraphs = []
        for paragraph in inspect.cleandoc(text).split("\n\n"):
            # docstring の改行は、英数字の隣なら空白にし、日本語の間なら取り除く
            paragraph = re.sub(r"(?<![0-9A-Za-z])\n(?![0-9A-Za-z])", "", paragraph)
            lines = self._split_lines(paragraph.replace("\n", " "), width)
            paragraphs.append("\n".join(indent + line for line in lines))
        return "\n\n".join(paragraphs)


def new_parser(prog: str, description: str | None) -> argparse.ArgumentParser:
    """``-h/--help`` だけを持つパーサー。オプション名の省略(``--conf``)は受け付けない。"""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=description,
        formatter_class=HelpFormatter,
        allow_abbrev=False,
        add_help=False,
    )
    # Python 3.14 からの色付けは、標準エラーへの表示でも標準出力が端末かどうかで決まり、
    # ファイルに色のコードが入ることがある
    parser.color = False
    parser.add_argument(
        "-h", "--help", action="help", help="この説明を表示して終了する"
    )
    return parser


def did_you_mean(word: str, names: Iterable[str]) -> str:
    """``word`` に近い名前が ``names`` にあれば、誤りの説明に添える文を返す。"""
    close = difflib.get_close_matches(word, names, n=1)
    return f"({close[0]} の誤りではありませんか?)" if close else ""


def parse_args(parser: argparse.ArgumentParser, args: list[str]) -> dict[str, Any]:
    """``args`` を読み、引数の名前 → 値を返す。オプションは位置引数の間にも書ける。

    ``parse_intermixed_args`` は使わない。``--`` の扱いが Python の版で違い、3.11 では
    ``startproject -- -p`` が「name が無い」という誤りになる。
    """
    # オプション名 → 定義。argparse に公開の取り出し方が無いため、非公開の表を読む
    known = parser._option_string_actions
    options: list[str] = []
    positionals: list[str] = []
    rest = list(args)
    while rest:
        arg = rest.pop(0)
        if arg == "--":
            positionals += rest
            break
        if arg == "-" or not arg.startswith("-"):
            positionals.append(arg)
            continue
        name = arg.partition("=")[0]
        # 後の条件は、-yy のようにまとめて書いた短いオプション(argparse が読む)
        if name not in known and arg[:2] not in known:
            parser.error(
                f"{name} というオプションはありません{did_you_mean(name, known)}"
            )
        if arg in known and known[arg].nargs is None:
            if not rest:
                parser.error(f"{arg} の値がありません")
            arg = f"{arg}={rest.pop(0)}"  # 値は - で始まっていてもよい
        options.append(arg)
    if any(name.startswith("-") for name in positionals):
        options.append("--")
    return vars(parser.parse_args(options + positionals))


def expand_args(args: list[str]) -> list[str]:
    """``~``・環境変数・ワイルドカードを展開する。一致するファイルが無ければそのまま返す。

    Windows の cmd.exe と PowerShell は、``*.csv`` などを展開せずにコマンドへ渡す。
    """
    expanded: list[str] = []
    for arg in args:
        arg = os.path.expandvars(os.path.expanduser(arg))
        expanded += glob.glob(arg, recursive=True) or [arg]
    return expanded
