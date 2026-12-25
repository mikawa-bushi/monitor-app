"""``.env`` の読み取り。書き方の決まりは python-dotenv と同じにしている。

2.7.0 までは python-dotenv で読んでいた。書き方が変わると、パスワードやキーが別の値として
読まれても気付けないため、引用符・エスケープ・コメント・``${名前}`` の扱いを揃える。
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

logger = logging.getLogger(__name__)

#: 行の先頭からキーまで。コメントだけの行にキーは無い。
_KEY = re.compile(r"\s*(?:export[^\S\n]+)?(?:'([^']+)'|(?!')([^=#\s]+))?[^\S\n]*")
#: ``=`` と値。引用符で囲んだ値には改行も書ける。囲まない値は行末まで(コメントを含む)。
_VALUE = re.compile(
    r"""=(?: [^\S\n]* (?: '(?P<single>(?:\\.|[^'\\])*)' | "(?P<double>(?:\\.|[^"\\])*)" )
           | (?![^\S\n]*['"]) (?P<plain>[^\n]*) )""",
    re.DOTALL | re.VERBOSE,
)
#: 値の後ろに書けるもの(コメント)と行末。
_END = re.compile(r"[^\S\n]*(?:#[^\n]*)?(?:\n|\Z)")
#: ``'D:\backup\'`` のように ``\`` で終わる値(``\'`` をエスケープと読むと閉じ忘れになる)。
_BACKSLASH_END = re.compile(
    rf"=[^\S\n]*'(?P<single>(?:\\.|[^'\\\n])*\\)'(?={_END.pattern})"
)
#: ``\'`` をエスケープと読んだため、次の ``名前='`` の ``'`` で閉じた値。その後ろが
#: ``#`` で始まる値だと、残りがコメントに読めて、次の行が誤りにもならずに消える。
_NEXT_LINE_TAKEN = re.compile(r"\n[^\n=]*=[^\S\n]*\Z")
#: ``${名前}`` と ``${名前:-既定}``。
_REFERENCE = re.compile(r"\$\{([^}:]*)(?::-([^}]*))?\}")
#: ``"`` で囲んだ値の中のエスケープのうち、その文字自身にならないもの。
_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
}


def read_env_file(path: Path) -> dict[str, str | None]:
    """``.env`` のキーと値を、書かれた順に返す(``=`` の無いキーの値は None)。

    ``${名前}`` は、このファイルの前の行の値、環境変数の順に探して置き換える。
    書き方の誤った行は、警告を出して読み飛ばす。
    """
    text = path.read_text(encoding="utf-8-sig")
    values: dict[str, str | None] = {}
    known: dict[str, str | None] = dict(os.environ)
    pos = 0
    while pos < len(text):
        key = _KEY.match(text, pos)
        name = key[1] or key[2]
        value = _VALUE.match(text, key.end()) if name else None
        pos = value.end() if value else key.end()
        end = _END.match(text, pos)
        if end is None or (value and _NEXT_LINE_TAKEN.search(value["single"] or "")):
            one_line = _BACKSLASH_END.match(text, key.end()) if name else None
            if one_line:
                value, end = one_line, _END.match(text, one_line.end())
        if end is None:
            logger.warning(
                "%s の %d 行目は書き方が正しくないため、無視します"
                "(引用符の閉じ忘れなど)",
                path,
                text.count("\n", 0, key.end()) + 1,
            )
            pos = text.find("\n", pos) + 1 or len(text)
            continue
        pos = end.end()
        if name:
            values[name] = known[name] = _decode(value, known) if value else None
    return values


def _decode(value: re.Match[str], known: dict[str, str | None]) -> str:
    parts = value.groupdict()
    if parts["single"] is not None:
        text = re.sub(r"\\(['\\])", r"\1", parts["single"])
    elif parts["double"] is not None:
        text = re.sub(
            r"\\(['\"\\abfnrtv])",
            lambda m: _ESCAPES.get(m[1], m[1]),
            parts["double"],
        )
    else:
        text = re.sub(r"\s+#.*", "", parts["plain"]).strip()
    return _REFERENCE.sub(lambda m: known.get(m[1], m[2] or "") or "", text)
