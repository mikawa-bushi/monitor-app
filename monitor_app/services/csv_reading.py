"""CSV の読み方の規則。一括取り込み・追記監視・点検(``check --data``)が同じものを使う。

文字コードの候補と判別、読めないときの読み直し(そのまま → 読めない行だけを飛ばす →
次の文字コード)、見出しと config.py の列の対応、値の変換、一度だけ出す知らせ。
DB には触れない(書き込みは :mod:`~monitor_app.services.importer`、点検は
:mod:`~monitor_app.services.csv_inspect`)。
"""

from __future__ import annotations

import codecs
import csv
import difflib
import logging
import re
from array import array
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from operator import methodcaller
from pathlib import Path
from typing import Any

from ..exceptions import CsvEncodingError, CsvFormatError
from ..settings.declarative import MonitorConfig
from ..settings.infer import numeric_kind
from . import csv_encoding
from .coercion import CoercionError
from .rows import HeaderPlan, RowConverter, normalize_name
from .value_limits import ValueLimits

logger = logging.getLogger("monitor_app.importer")

#: 文字コードの判別に読むファイル先頭のバイト数。
_SNIFF_BYTES = 64 * 1024
_EOL = re.compile(rb"\r\n|\r|\n")
#: 列名から str と推論した列が数値ばかりか(DX-08)を確かめる値の数(列ごと)。
_TYPE_HINT_SAMPLE = 10_000
#: 取り込み警告に並べる行番号の最大数。
_MAX_LISTED_LINES = 10
#: 警告に載せる型変換のエラー文の最大の長さ(長い値をそのまま並べない — D3-09)。
_MAX_MESSAGE = 200
#: 行から NUL を取り除く(電源断で 0 埋めになった部分。行の区切りは変わらない)。
_STRIP_NUL = methodcaller("replace", "\x00", "")
#: 取り込み結果(TableImportResult・ImportReport)にも同じ内容が入るログの印。
#: ``import-csv`` は結果の一覧に表示するため、このログを出さない(D5-06)。
IN_RESULT = {"monitor_in_result": True}


class _BadRow(list):
    """読めなかった行の代わりに置く行(``message`` は警告に載せる理由)。

    空行(取り込みは数えずに飛ばす)と区別するため、空のセルを 1 つ持つ。
    """

    def __init__(self, message: str) -> None:
        super().__init__(("",))
        self.message = message


def _unparsable_message(exc: csv.Error) -> str:
    return f"CSV として読めないため、この行は取り込みません({exc})"


def _whole_lines(data: bytes, *, from_start: bool, to_end: bool) -> bytes:
    """``data`` から、途中で切れた最初・最後の行を除いた部分(行の区切りはバイトで探す)。"""
    if not from_start:
        first = _EOL.search(data)
        data = data[first.end() :] if first else b""
    if not to_end:
        data = data[: max(data.rfind(b"\n"), data.rfind(b"\r")) + 1]
    return data


class _PlanMismatch(Exception):
    """別の文字コードで読み直したらヘッダの対応が変わった(その文字コードは使わない)。"""


class _MostlyUndecodable(Exception):
    """読めない行を飛ばして読んだが、読めた ASCII 以外の行の方が多くなかった
    (その文字コードのファイルではない)。"""


class _CheckedPlan:
    """読めなかった行を、型変換の失敗(行番号つきの警告を残して読み飛ばす)にする変換。

    ``stats`` を渡すと、セルの中の読めないバイト(``surrogateescape`` の代用文字)も
    調べ、読めた ASCII 以外の行・読めなかった行を数える(読めない行だけを飛ばして読む
    ときだけ使う。ふだんの取り込みには挟まない)。
    """

    def __init__(self, plan: Any, encoding: str, stats: _Stats | None = None) -> None:
        self._convert = plan.convert
        self._stats = stats
        self._message = _undecodable_message(encoding)

    def convert(self, raw: Sequence[str]) -> dict[str, Any]:
        if type(raw) is _BadRow:
            raise CoercionError(raw.message)
        stats = self._stats
        if stats is not None:
            non_ascii = False
            for cell in raw:
                if not cell.isascii():
                    if csv_encoding.has_escaped(cell):
                        stats.bad += 1
                        raise CoercionError(self._message)
                    non_ascii = True
            if non_ascii:
                stats.good += 1
        return self._convert(raw)


@dataclass
class _Stats:
    """1 回の読み取りの集計(スキップ数・警告・行番号)。"""

    skipped: int = 0
    rows: int = 0
    warnings: list[str] = field(default_factory=list)
    blank_lines: list[int] = field(default_factory=list)
    #: 直前に読んだ行の行番号(ヘッダが 1 行目。空行は数えない)。
    line: int = 1
    hint: _NumericHint | None = None
    #: 読めない行を飛ばして読んだときの、読めた ASCII 以外の行 / 読めなかった行の数。
    good: int = 0
    bad: int = 0
    #: すべての行を書き込み終えた(DB のエラーが行の書き込み中か後かを見分ける)。
    written: bool = False


class _KeyTracker:
    """CSV の中で重複した主キーを探す(重複したら最初の行番号を返す)。

    昇順に並んだ整数の主キー(よくある CSV)は 8 バイト整数の配列で覚え、並びが崩れた
    分だけを辞書で覚える(大きな CSV でもメモリを使いすぎない)。
    """

    _LIMIT = 2**63

    def __init__(self) -> None:
        self.keys = array("q")
        self.lines = array("q")
        self.others: dict[Any, int] = {}

    def first_line(self, key: Any, line: int) -> int | None:
        """``key`` が既に出ていればその行番号、初めてなら覚えて None。"""
        keys = self.keys
        if type(key) is int and -self._LIMIT <= key < self._LIMIT:
            if not keys or key > keys[-1]:
                # 覚えたどの主キーより大きい(並びが崩れた分もそれより小さい)
                keys.append(key)
                self.lines.append(line)
                return None
            i = bisect_left(keys, key)
            if i < len(keys) and keys[i] == key:
                return self.lines[i]
        first = self.others.setdefault(key, line)
        return first if first != line else None


class _NumericHint:
    """列名から str と推論した列の値が数値ばかりかを見る(DX-08)。

    列ごとに空でない値を最大 ``limit`` 個まで調べ、数値でない値が 1 つでもあれば
    その列は対象から外す(先頭の数行で外れるため、通常は負荷にならない)。数値かどうかは
    ``serve`` の推論・``check`` と同じ判定(:func:`~monitor_app.settings.infer.numeric_kind`。
    先頭が 0 の ``007`` や 2**53 を超える長い番号は数値にしない — D7-03)。
    """

    def __init__(self, columns: Sequence[str], limit: int = _TYPE_HINT_SAMPLE) -> None:
        #: 列 → [数値の個数, すべて整数か]
        self.pending: dict[str, list[Any]] = {col: [0, True] for col in columns}
        self.numeric: dict[str, str] = {}
        self.limit = limit
        self.active = bool(self.pending)

    def observe(self, record: dict[str, Any]) -> None:
        decided: list[tuple[str, bool]] = []
        for col, state in self.pending.items():
            value = record.get(col)
            if value is None or type(value) is not str:
                continue
            text = value.strip()
            if not text:
                continue
            kind = numeric_kind(text)
            if kind is None:
                decided.append((col, False))
                continue
            state[0] += 1
            if state[1] and kind != "int":
                state[1] = False
            if state[0] >= self.limit:
                decided.append((col, True))
        for col, numeric in decided:
            _count, integral = self.pending.pop(col)
            if numeric:
                self.numeric[col] = "int" if integral else "float"
        self.active = bool(self.pending)

    def finish(self) -> dict[str, str]:
        """空でない値がすべて数値だった列 → 勧める型(int / float)。"""
        for col, (count, integral) in self.pending.items():
            if count:
                self.numeric[col] = "int" if integral else "float"
        self.pending = {}
        self.active = False
        return self.numeric


class CsvRules:
    """CSV の読み方(文字コード・見出しの対応・値の変換)と、一度だけ出す知らせの記録。

    ``encoding`` は ``"auto"``(既定。UTF-8 で読み、読めなければ ``encoding_fallback``
    の文字コードを順に試す)か、``"utf-8-sig"`` / ``"cp932"`` などの固定の文字コード。
    列の変換器と知らせの記録はこのオブジェクトが持つため、同じ知らせを繰り返さない
    範囲(取り込み 1 つ・点検 1 回)ごとに 1 つ作る。
    """

    def __init__(
        self,
        config: MonitorConfig,
        encoding: str = "auto",
        *,
        encoding_fallback: str | Sequence[str] | None = "cp932",
    ) -> None:
        self.config = config
        self.encoding = encoding
        self.encoding_fallback: list[str] = csv_encoding.split_encodings(
            encoding_fallback
        )
        self._converters: dict[str, RowConverter] = {}
        #: 一度だけ出す警告の記録(文字コードの判別、DX-08 の型の推奨)。
        self._warned: set = set()

    # ------------------------------------------------------------------
    # 文字コード
    # ------------------------------------------------------------------
    @property
    def auto(self) -> bool:
        return csv_encoding.is_auto(self.encoding)

    def encoding_candidates(self) -> list[str]:
        """全体を読むときに試す文字コード(``auto`` なら UTF-8 → 予備の順)。"""
        return csv_encoding.candidates(self.encoding, self.encoding_fallback)

    def is_fallback(self, encoding: str) -> bool:
        return self.auto and not csv_encoding.is_utf8(encoding)

    def fallback_message(self, path: Path, encoding: str) -> str:
        return (
            f"{path.name}: UTF-8 として読めないため {encoding} で読み込みました"
            "(文字化けする場合は .env の MONITOR_CSV_ENCODING で CSV の文字コードを"
            f"指定してください。例: MONITOR_CSV_ENCODING={encoding})"
        )

    def warn_once(self, key: tuple[str, ...], message: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            logger.warning("%s", message, extra=IN_RESULT)

    def sniff(self, path: Path) -> tuple[list[str], list[str] | None]:
        """先頭を読んで文字コードを選び、(試す文字コード, ヘッダ) を返す。

        先頭が読めなくても、読めた ASCII 以外の行の方が多ければその文字コードを選ぶ
        (UTF-8 の CSV に壊れたバイトが混じっただけ。読めない行は取り込みで飛ばす)。
        """
        candidates = self.encoding_candidates()
        with path.open("rb") as fh:
            head = fh.read(_SNIFF_BYTES)
            at_eof = not fh.read(1)
        lines = _whole_lines(head, from_start=True, to_end=at_eof)
        error: UnicodeDecodeError | None = None
        for i, encoding in enumerate(candidates):
            errors = "strict"
            try:
                _decode_head(encoding, head, at_eof)
            except UnicodeDecodeError as exc:
                error = exc
                if csv_encoding.line_evidence(lines, encoding) <= 0:
                    continue
                errors = "surrogateescape"
            with path.open(newline="", encoding=encoding, errors=errors) as fh:
                header = _read_header(csv.reader(map(_STRIP_NUL, fh)), path)
            if header is not None and any(map(csv_encoding.has_escaped, header)):
                continue
            return candidates[i:], header
        raise self.encoding_error(path, error)

    def encoding_error(
        self, path: Path, exc: UnicodeDecodeError | None
    ) -> CsvEncodingError:
        reason = f"({exc.reason})" if exc is not None else ""
        if self.auto:
            tried = ", ".join(self.encoding_candidates())
            return CsvEncodingError(
                f"{path.name} を文字コード {tried} のどれでも読めません{reason}",
                "CSV の文字コードを .env の MONITOR_CSV_ENCODING で指定してください"
                "(例: MONITOR_CSV_ENCODING=cp932)",
            )
        return CsvEncodingError(
            f"{path.name} を文字コード {self.encoding} として読めません{reason}",
            "Excel で保存した CSV なら .env に MONITOR_CSV_ENCODING=cp932 を設定するか、"
            "MONITOR_CSV_ENCODING=auto(自動判別)にしてください",
        )

    def read_with_fallback(
        self,
        path: Path,
        encodings: Sequence[str],
        plan: HeaderPlan | None,
        attempt: Callable[..., Any],
    ) -> Any:
        """``encodings`` を順に試して ``attempt(文字コード, 期待する見出しの対応,
        読めない行を飛ばすか)`` を実行し、その結果を返す。

        2 つ目からの文字コードでは、見出しの対応が ``plan`` と同じことを期待する。
        途中で読めなくなったら(UnicodeDecodeError)、同じ文字コードで読めない行だけを
        飛ばして読み直す。読めた ASCII 以外の行が読めなかった行より多ければ(UTF-8 の
        CSV に壊れたバイトが混じっただけ — D3-02)その結果を使い、そうでなければ次の
        文字コードで最初から読み直す(先頭がたまたま UTF-8 として読めた cp932 の CSV)。
        どれでも読めなければ :class:`CsvEncodingError`。
        """
        for i, encoding in enumerate(encodings):
            last = i == len(encodings) - 1
            expect = None if i == 0 else plan
            error: UnicodeDecodeError | None = None
            for lossy in (False, True):
                try:
                    return attempt(encoding, expect, lossy)
                except _PlanMismatch:
                    if last:
                        raise self.encoding_error(path, None) from None
                    break
                except UnicodeDecodeError as exc:
                    error = exc  # 読めない行だけを飛ばして読み直す
                except _MostlyUndecodable:
                    if last:
                        raise self.encoding_error(path, error) from error
                    break
        raise AssertionError("unreachable")  # pragma: no cover - 候補は 1 つ以上

    # ------------------------------------------------------------------
    # 見出しの対応と値の変換
    # ------------------------------------------------------------------
    def converter(self, table_name: str) -> RowConverter:
        conv = self._converters.get(table_name)
        if conv is None:
            conv = self._converters[table_name] = RowConverter(
                self.config.tables[table_name]
            )
        return conv

    def new_hint(self, table_name: str, *, quiet: bool = False) -> _NumericHint | None:
        """DX-08 の型の推奨を調べる準備(警告済みの列は調べない。``quiet`` は全列)。"""
        columns = [
            col
            for col in self.converter(table_name).inferred_str_columns()
            if quiet or ("numeric", table_name, col) not in self._warned
        ]
        return _NumericHint(columns) if columns else None

    def warn_numeric(self, table_name: str, numeric: dict[str, str]) -> list[str]:
        """数値ばかりの str 列を 1 度だけ警告し、出した警告文を返す(DX-08)。"""
        messages = []
        for col, kind in numeric.items():
            key = ("numeric", table_name, col)
            if key in self._warned:
                continue
            self._warned.add(key)
            message = (
                f"{table_name}.{col}: 列名から str(文字列)と推論しましたが、CSV の値は"
                "すべて数値です。数値として集計・並べ替え・比較するには config.py の"
                f' columns で型を明示してください(例: {{"{col}": "{kind}"}}。作成済みの'
                "テーブルの列の型は変わりません)"
            )
            logger.warning("%s", message, extra=IN_RESULT)
            messages.append(message)
        return messages

    def records(
        self,
        table_name: str,
        path: Path,
        encoding: str,
        stats: _Stats,
        *,
        expect: HeaderPlan | None = None,
        lossy: bool = False,
        limits: ValueLimits | None = None,
    ) -> Iterator[dict[str, Any]]:
        """CSV を 1 行ずつ変換して返す(``csv.DictReader`` と同じ解釈)。

        ``lossy=True`` は読めないバイトを含む行を読み飛ばす(警告に残す)。``limits`` は
        DB の列の制限(超える値の行を読み飛ばす)。
        """
        errors = "surrogateescape" if lossy else "strict"
        with path.open(newline="", encoding=encoding, errors=errors) as fh:
            reader = csv.reader(map(_STRIP_NUL, fh))
            header = _read_header(reader, path)
            if header is None:
                return
            plan = self.converter(table_name).header_plan(header)
            if expect is not None and _plan_key(plan) != _plan_key(expect):
                raise _PlanMismatch()
            converter: Any = plan
            if limits is not None:
                converter = limits.guard(plan)
            if lossy:
                converter = _CheckedPlan(converter, encoding, stats)
            yield from _convert_rows(reader, converter, path.name, stats)


def _read_header(reader, path: Path) -> list[str] | None:
    try:
        return next(reader, None)
    except csv.Error as exc:
        raise CsvFormatError(
            f"{path.name} の見出し(1 行目)を CSV として読めません({exc})",
            "CSV ファイルが壊れていないか、カンマ区切りの CSV かを確認してください",
        ) from exc


def _convert_rows(
    rows: Iterable[list[str]], plan: Any, name: str, stats: _Stats
) -> Iterator[dict[str, Any]]:
    convert = plan.convert
    hint = stats.hint
    line = stats.line
    produced = 0
    it = iter(rows)
    try:
        while True:
            try:
                for raw in it:
                    if not raw:  # 空行(csv.DictReader と同じく行番号にも数えない)
                        continue
                    line += 1
                    try:
                        record = convert(raw)
                    except CoercionError as exc:
                        stats.skipped += 1
                        stats.warnings.append(f"{name} {line}行目: {_clip(str(exc))}")
                        continue
                    if not record:
                        continue
                    for value in record.values():
                        if value is not None and (
                            type(value) is not str or value.strip()
                        ):
                            break
                    else:  # 値がすべて空(Excel のカンマだけの行)
                        stats.skipped += 1
                        stats.blank_lines.append(line)
                        continue
                    if hint is not None and hint.active:
                        hint.observe(record)
                    produced += 1
                    yield record
            except csv.Error as exc:
                # CSV として読めない行(長すぎるセルなど): その行だけを読み飛ばす(D3-09)
                line += 1
                stats.skipped += 1
                stats.warnings.append(f"{name} {line}行目: {_unparsable_message(exc)}")
                continue
            break
    finally:
        stats.line = line
        stats.rows += produced


def _blank_message(path: Path, stats: _Stats) -> str | None:
    if not stats.blank_lines:
        return None
    return (
        f"{path.name}: 値がすべて空の行を {len(stats.blank_lines)} 行スキップ"
        f"しました({_line_list(stats.blank_lines)})"
    )


def _row_warnings(path: Path, stats: _Stats) -> list[str]:
    """行ごとの警告(型変換の失敗)と、値がすべて空の行のまとめ。"""
    blank = _blank_message(path, stats)
    return stats.warnings + ([blank] if blank else [])


def _did_you_mean(plan: HeaderPlan, missing: Sequence[str]) -> str:
    if not plan.unknown:
        return ""
    by_norm = {normalize_name(cell): cell for cell in plan.unknown}
    hints = []
    for col in missing:
        close = difflib.get_close_matches(
            normalize_name(col), list(by_norm), n=1, cutoff=0.6
        )
        if close:
            hints.append(f"'{by_norm[close[0]]}' → {col}?")
    if hints:
        return "(CSV の列: " + ", ".join(hints) + ")"
    return "(CSV にある列: " + ", ".join(plan.unknown) + ")"


def _line_list(lines: Sequence[int]) -> str:
    """``3, 4, 6 行目`` / ``3, 4, …, 12 行目ほか 15 行`` の形の行番号の並び。"""
    shown = ", ".join(str(n) for n in lines[:_MAX_LISTED_LINES]) + " 行目"
    if len(lines) > _MAX_LISTED_LINES:
        shown += f"ほか {len(lines) - _MAX_LISTED_LINES} 行"
    return shown


def _clip(message: str, limit: int = _MAX_MESSAGE) -> str:
    """長いエラー文の真ん中を省く(長い値を警告にそのまま並べない — D3-09)。"""
    if len(message) <= limit:
        return message
    half = limit // 2
    return message[:half] + " … " + message[-half:]


def _undecodable_message(encoding: str) -> str:
    return (
        f"文字コード {csv_encoding.label(encoding)} として読めないバイトを含むため、"
        "この行は取り込みません"
    )


def _decode_head(encoding: str, head: bytes, at_eof: bool) -> str:
    """ファイルの先頭 ``head`` を ``encoding`` で読む(末尾で切れた多バイト文字は許す)。"""
    return codecs.getincrementaldecoder(encoding)().decode(head, final=at_eof)


def _numbered_rows(reader) -> Iterator[tuple[int, list[str]]]:
    """CSV の行を (行番号, セル) で返す(行番号は取り込みの警告と同じ数え方)。

    CSV として読めない行は :class:`_BadRow` で返す。
    """
    line = 1
    it = iter(reader)
    while True:
        try:
            for raw in it:
                if not raw:
                    continue
                line += 1
                yield line, raw
        except csv.Error as exc:
            line += 1
            yield line, _BadRow(_unparsable_message(exc))
            continue
        return


def _all_blank(record: dict[str, Any]) -> bool:
    return all(
        value is None or (type(value) is str and not value.strip())
        for value in record.values()
    )


def _plan_key(plan: HeaderPlan) -> list[tuple[int, str]]:
    return [(idx, col) for idx, col, _conv in plan.cells]
