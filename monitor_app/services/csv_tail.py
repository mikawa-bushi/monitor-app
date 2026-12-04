"""追記監視: CSV の前回の続き(バイト位置)から完全な行だけを取り込む(PERF-05, PERF-06)。

:class:`CsvTail` が取り込み(``importer.tail``)、:class:`TailCursors` が読み取り位置を
``_ingest_state`` に保存する。読み取り位置は取り込んだ行と同じトランザクションで保存し、
再起動後もその続きから読む(停止中に追記された行も取りこぼさない — D3-03)。

CSV の行の区切りは引用符の外の改行だけ(``csv`` モジュールと同じ解釈)。改行・引用符の
バイトは、追記監視で使える文字コード(:data:`~monitor_app.services.csv_encoding.TAILABLE_CODECS`)
の多バイト文字の途中に現れないため、文字コードを決める前のバイト列のまま区切りを探せる。
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from ..db import bulk
from ..db.engine import Database
from ..db.ingest_state import IngestStateStore
from ..db.registry import TableRegistry
from ..exceptions import CsvEncodingError
from . import csv_encoding
from .csv_reading import (
    _EOL,
    _SNIFF_BYTES,
    CsvRules,
    _BadRow,
    _CheckedPlan,
    _convert_rows,
    _did_you_mean,
    _MostlyUndecodable,
    _row_warnings,
    _Stats,
    _undecodable_message,
    _unparsable_message,
    _whole_lines,
)
from .rows import HeaderPlan
from .value_limits import ValueLimits

logger = logging.getLogger("monitor_app.importer")

#: 追記監視が 1 回に読むバイト数(大きなファイルでもメモリを一定に保つ)。
_TAIL_BLOCK = 1 << 20
#: ファイルの差し替え・書き換えの検出に覚えておく先頭/直前のバイト数。
_WINDOW = 4096
#: 引用符の中で行が終わっているか(書きかけの行か)を確かめるための番兵の行。
_SENTINEL = "\uffff\n"
#: 追記監視の読み取り位置を保存する ``_ingest_state`` のキーの接頭辞。
TAIL_KEY_PREFIX = "csv:"


@dataclass
class TailState:
    """追記監視(:meth:`CsvTail.append`)のファイルごとの読み取り位置。"""

    #: 次に読むバイト位置(取り込み済みの最後の完全な行の直後)。
    offset: int = 0
    #: ヘッダ(ファイル先頭の行)。
    header: list[str] | None = None
    #: ファイルの識別子 (st_dev, st_ino)。
    identity: tuple[int, int] | None = None
    #: 読み取りに使っている文字コード(``auto`` で判別したもの)。
    encoding: str | None = None
    #: 読み取り済みのデータ行数(参考値)。
    records: int = 0
    #: ファイル先頭と読み取り位置の直前のバイト列(差し替え・書き換えの検出用)。
    head: bytes = b""
    tail: bytes = b""
    #: 追記の読み取りに向かない文字コード(UTF-16 など)なら毎回ファイル全体を読む。
    full_read: bool = False
    plan: HeaderPlan | None = field(default=None, repr=False)
    #: 読み取りに使っている文字コードで読めた ASCII 以外の行の数から、読めなかった行の
    #: 数を引いた値。正のあいだは、読めない行があってもその行だけを読み飛ばし、別の
    #: 文字コードに切り替えない(UTF-8 の CSV の壊れた 1 行で以後を cp932 として読まない
    #: — D3-01)。
    evidence: int = 0
    #: 読み取り位置を保存する ``_ingest_state`` のキー(None なら保存しない — D3-03)。
    key: str | None = None

    def reset(self) -> None:
        """ファイルの先頭から読み直す状態にする。"""
        self.offset = 0
        self.header = None
        self.encoding = None
        self.records = 0
        self.head = b""
        self.tail = b""
        self.plan = None
        self.evidence = 0


def _count_lines(data: bytes, end: int) -> int:
    return (
        data.count(b"\n", 0, end)
        + data.count(b"\r", 0, end)
        - data.count(b"\r\n", 0, end)
    )


def _complete_prefix(data: bytes) -> tuple[int, int]:
    """``data``(行の先頭から始まるバイト列)のうち、完全な行だけの部分の長さと行数。

    改行は引用符の外にあるものだけを行の区切りとみなす(``csv`` モジュールと同じ
    解釈)。引用符を含む部分は latin-1(1 バイト = 1 文字)として ``csv`` で区切りを
    確かめる(改行・引用符のバイトは対応する文字コードの多バイト文字に現れない)。
    """
    cut = max(data.rfind(b"\n"), data.rfind(b"\r")) + 1
    if cut == 0:
        return 0, 0
    if data.find(b'"', 0, cut) < 0:
        return cut, _count_lines(data, cut)
    text = data[:cut].decode("latin-1").replace("\x00", "")
    try:
        count, consumed = _scan_complete(data, cut, text, None)
    except csv.Error:
        rows, consumed = _parse_complete_safe(data, cut, text)
        count = len(rows)
    return consumed, count


def _parse_complete(data: bytes, cut: int, text: str) -> tuple[list[list[str]], int]:
    """``data[:cut]``(``text`` はそのデコード結果)を行に分け、最後の行が引用符の中で
    終わっていれば(書きかけ)その行を除く。戻り値は (完全な行, そのバイト長)。"""
    if data.find(b'"', 0, cut) < 0:
        return list(csv.reader(io.StringIO(text, newline=""))), cut
    rows: list[list[str]] = []
    _count, consumed = _scan_complete(data, cut, text, rows)
    return rows, consumed


def _scan_complete(
    data: bytes, cut: int, text: str, rows: list[list[str]] | None
) -> tuple[int, int]:
    """引用符を含む ``data[:cut]`` の完全な行を数え(``rows`` があれば足し)、
    (行数, そのバイト長) を返す。"""
    ends = [m.end() for m in _EOL.finditer(data, 0, cut)]
    lines = len(ends)
    count = done = 0
    reader = csv.reader(io.StringIO(text + _SENTINEL, newline=""))
    for row in reader:
        if reader.line_num > lines:
            # 番兵の行まで読んだ: 番兵だけの行なら全行が完全、そうでなければ最後の行は
            # 引用符が閉じていない(書きかけ)。
            break
        if rows is not None:
            rows.append(row)
        count += 1
        done = reader.line_num
    return count, (ends[done - 1] if done else 0)


def _parse_complete_safe(
    data: bytes, cut: int, text: str
) -> tuple[list[list[str]], int]:
    """:func:`_parse_complete` と同じだが、CSV として読めない行(長すぎるセルなど)を
    :class:`_BadRow` に置き換えて続きを読む(追記監視を止めない — D3-09)。"""
    ends = [m.end() for m in _EOL.finditer(data, 0, cut)]
    lines = len(ends)
    rows: list[list[str]] = []
    done = 0
    reader = csv.reader(io.StringIO(text + _SENTINEL, newline=""))
    while True:
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            if reader.line_num > lines:
                break
            rows.append(_BadRow(_unparsable_message(exc)))
            done = reader.line_num
            continue
        if reader.line_num > lines:
            break
        rows.append(row)
        done = reader.line_num
    return rows, (ends[done - 1] if done else 0)


def _read_at(fh, start: int, size: int) -> bytes:
    fh.seek(start)
    return fh.read(size)


def _first_record_end(data: bytes) -> int:
    """``data``(ファイルの先頭)のうち、最初の行(ヘッダ)の終わりのバイト位置。"""
    first_eol = _EOL.search(data)
    if first_eol is None:
        return len(data)
    if data.find(b'"', 0, first_eol.end()) < 0:
        return first_eol.end()
    # 引用符の中に改行がある見出し: csv で 1 行分を読み、その行数だけ進む。
    ends = [m.end() for m in _EOL.finditer(data)]
    reader = csv.reader(
        io.StringIO(data.decode("latin-1").replace("\x00", ""), newline="")
    )
    try:
        next(reader, None)
    except csv.Error:
        return first_eol.end()
    return ends[min(reader.line_num, len(ends)) - 1]


# ---------------------------------------------------------------------------
# 読み取り位置の保存(``_ingest_state`` のカーソル。VARCHAR(255) に収まる JSON — D3-03)
#
# 先頭と読み取り位置の直前のバイト列は、長さと CRC32 だけを保存する(再起動したとき、
# ファイルのその部分が変わっていなければ続きから読む)。
# ---------------------------------------------------------------------------
def _window_crc(data: bytes) -> list[int]:
    return [len(data), zlib.crc32(data)]


def tail_cursor(state: TailState) -> str:
    """読み取り位置を保存する文字列(JSON)。"""
    payload: dict[str, Any]
    if state.full_read:
        payload = {"f": 1, "r": state.records}
    else:
        payload = {
            "o": state.offset,
            "r": state.records,
            "e": state.encoding,
            "v": state.evidence,
            "h": _window_crc(state.head),
            "t": _window_crc(state.tail),
        }
    return json.dumps(payload, separators=(",", ":"))


def parse_tail_cursor(
    raw: str | None, key: str | None = None
) -> tuple[TailState, dict[str, tuple[int, int]]] | None:
    """:func:`tail_cursor` の逆。(読み取り位置, 窓の (長さ, CRC32))。形式が違えば None。"""
    try:
        data = json.loads(raw) if raw else None
        if not isinstance(data, dict):
            return None
        if data.get("f"):
            return TailState(full_read=True, records=int(data["r"]), key=key), {}
        state = TailState(
            offset=int(data["o"]),
            records=int(data["r"]),
            encoding=data.get("e"),
            evidence=int(data.get("v", 0)),
            key=key,
        )
        windows = {name: (int(data[name][0]), int(data[name][1])) for name in "ht"}
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        return None
    return state, windows


def restore_windows(
    fh, size: int, state: TailState, windows: dict[str, tuple[int, int]]
) -> str | None:
    """保存した窓がファイルと一致すれば ``state`` に読み込み、違えばその理由を返す。"""
    if size < state.offset:
        return "ファイルが小さくなっている"
    for name, reason in (
        ("h", "ファイルが差し替えられている"),
        ("t", "ファイルが書き換えられている"),
    ):
        length, crc = windows[name]
        begin = 0 if name == "h" else state.offset - length
        window = _read_at(fh, begin, length) if begin >= 0 else b""
        if len(window) != length or zlib.crc32(window) != crc:
            return reason
        if name == "h":
            state.head = window
        else:
            state.tail = window
    return None


def tail_key(table_name: str) -> str:
    """追記監視の読み取り位置を保存する ``_ingest_state`` のキー。"""
    return TAIL_KEY_PREFIX + table_name


class TailCursors:
    """追記監視の読み取り位置(``_ingest_state`` の ``csv:<テーブル>`` の行)。

    この行を読み書き・削除するのはこのクラスだけ。保存先の表は最初に読み書きするときに作る。
    """

    def __init__(self, db: Database) -> None:
        self.db = db
        self._store: IngestStateStore | None = None

    def create(self) -> IngestStateStore:
        """保存先の表を(無ければ)作る。取り込みのトランザクションの前に呼ぶ。"""
        if self._store is None:
            store = IngestStateStore(self.db)
            store.create()
            self._store = store
        return self._store

    def load(self, table_name: str) -> str | None:
        """保存した読み取り位置(:func:`tail_cursor` の文字列。無ければ None)。"""
        return self.create().get(tail_key(table_name))

    def save(self, state: TailState, conn: Connection | None = None) -> None:
        """読み取り位置を保存する(``state.key`` が無ければ何もしない)。"""
        if state.key is not None:
            self.create().set(state.key, tail_cursor(state), conn=conn)

    def forget(self, conn: Connection, tables: Sequence[str]) -> None:
        """全体の取り込みで書き込んだテーブルの、保存した読み取り位置を消す。

        追記監視が古い位置の続きから読むと、取り込んだばかりの行をもう一度入れてしまう
        (主キーの無い CSV では重複する)。消すと監視は今のファイル末尾から読む。
        """
        if not tables or not inspect(conn).has_table("_ingest_state"):
            return
        store = self._store or IngestStateStore(self.db)
        for name in tables:
            store.delete(tail_key(name), conn=conn)


class CsvTail:
    """追記監視: CSV の前回の続き(バイト位置)から完全な行だけを取り込む(PERF-05, PERF-06)。

    :class:`~monitor_app.services.importer.CsvImporter` が作り、``importer.tail`` として
    渡す。CSV の読み方(``rules``)、DB の列の制限の memo、``on_change`` の通知は一括
    取り込みと共有する(キャッシュと 1 度だけの知らせの寿命が取り込み器と同じになる)。
    """

    def __init__(
        self,
        registry: TableRegistry,
        db: Database,
        rules: CsvRules,
        cursors: TailCursors,
        *,
        value_limits: Callable[[Connection, str], ValueLimits | None],
        notify_change: Callable[[], None],
    ) -> None:
        self.registry = registry
        self.db = db
        self.rules = rules
        self.cursors = cursors
        self._value_limits = value_limits
        self._notify_change = notify_change

    def read_rows(
        self, table_name: str, csv_path: Path
    ) -> tuple[list[dict[str, object]], int, list[str]]:
        """CSV を読み、設定列に絞って論理型へ変換した行リストを返す。

        戻り値は ``(rows, skipped, warnings)``。未知列は破棄。型変換に失敗した
        行と、値がすべて空の行(Excel が書き出すカンマだけの行)はスキップして
        警告に積む。DB の列に入らない値の行も同じ(取り込みと同じ行を数える)。
        """
        path = Path(csv_path)
        encodings, _header = self.rules.sniff(path)
        with self.db.connect() as conn:
            limits = self._value_limits(conn, table_name)

        def attempt(encoding: str, _expect: HeaderPlan | None, lossy: bool):
            stats = _Stats()
            records = self.rules.records(
                table_name, path, encoding, stats, lossy=lossy, limits=limits
            )
            try:
                rows = list(records)
            finally:
                records.close()
            if lossy and stats.good <= stats.bad:
                raise _MostlyUndecodable()
            return rows, stats

        rows, stats = self.rules.read_with_fallback(path, encodings, None, attempt)
        return rows, stats.skipped, _row_warnings(path, stats)

    def append_since(
        self, table_name: str, csv_path: Path, *, start_row: int
    ) -> tuple[int, int]:
        """ファイル全体を読み、既読 ``start_row`` 行を超えた分のみ挿入する(#9)。

        戻り値は ``(inserted, total_valid_rows)``。ファイル縮小・差し替え時
        (``start_row > total``)は先頭から取り込み直す。主キーが既にある行は読み
        飛ばす。追記監視は通常 :meth:`append` を使い、これは追記の読み取りに
        向かない文字コード(UTF-16 など)のときだけ使う。
        """
        rows, _skipped, warnings = self.read_rows(table_name, csv_path)
        for w in warnings:
            logger.warning("%s", w)
        total = len(rows)
        if start_row > total:  # 縮小/差し替え → 先頭から
            start_row = 0
        new_rows = rows[start_row:]
        inserted = 0
        if new_rows:
            with self.db.connect() as conn:
                inserted = bulk.insert_in_chunks(
                    conn, self.registry.get(table_name), new_rows, on_conflict="ignore"
                )
            logger.info(
                "appended %s: %d new rows (total %d)", table_name, len(new_rows), total
            )
            if inserted:
                self._notify_change()
        return inserted, total

    def count_rows(self, table_name: str, csv_path: Path) -> int:
        """有効行数のみ返す。"""
        rows, _skipped, _warnings = self.read_rows(table_name, csv_path)
        return len(rows)

    def init(self, table_name: str, csv_path: Path) -> TailState:
        """追記監視の開始時の読み取り位置(取り込み済みとみなす位置)を作る。

        ファイル末尾の完全な行の直後を位置にする(起動前からある行は取り込み直さない。
        書きかけの最後の行は、改行が届いてから取り込む)。``records`` は既存の行数
        (参考値)。文字コードはファイルの先頭と末尾の部分から判別する。
        """
        path = Path(csv_path)
        state = TailState()
        if not self._tailable():
            state.full_read = True
            state.records = self.count_rows(table_name, path)
            return state
        st = os.stat(path)
        state.identity = (st.st_dev, st.st_ino)
        with path.open("rb") as fh:
            end, lines = 0, 0
            carry = b""
            while True:
                block = fh.read(_TAIL_BLOCK)
                data = carry + block if carry else block
                consumed, count = _complete_prefix(data) if data else (0, 0)
                end += consumed
                lines += count
                carry = data[consumed:]
                if not block:
                    break
            if end:
                first = _read_at(fh, 0, min(end, _TAIL_BLOCK))
                header = first[: _first_record_end(first)]
                rows, _consumed, _checked = self._tail_rows(path, header, state)
                if rows:
                    self._set_tail_header(table_name, path, state, rows[0])
                state.head = _read_at(fh, 0, min(end, _WINDOW))
                state.tail = _read_at(fh, max(end - _WINDOW, 0), min(end, _WINDOW))
                self._judge_encoding(state, fh, end)
            state.offset = end
            state.records = max(lines - 1, 0)
        return state

    def _judge_encoding(self, state: TailState, fh, end: int) -> None:
        """ファイルの先頭と末尾の部分から、追記を読む文字コードとその確かさを決める。

        見出しが ASCII だけでも、データが cp932 なら cp932 で読み始め、UTF-8 の
        データがあれば壊れた 1 行で cp932 に切り替えない(D3-01)。
        """
        head = _whole_lines(
            _read_at(fh, 0, min(end, _SNIFF_BYTES)),
            from_start=True,
            to_end=end <= _SNIFF_BYTES,
        )
        start = max(end - _WINDOW, 0)
        tail = _whole_lines(state.tail, from_start=start == 0, to_end=True)
        sample = head + tail if start >= len(head) else head
        if sample.isascii():
            return
        current = state.encoding or csv_encoding.UTF8_FIRST
        chain = {csv_encoding.codec_name(current): current}
        if self.rules.auto:
            for encoding in self.rules.encoding_candidates():
                chain.setdefault(csv_encoding.codec_name(encoding), encoding)
        for encoding in chain.values():
            evidence = csv_encoding.line_evidence(sample, encoding)
            if evidence > 0:
                name = csv_encoding.codec_name(encoding)
                state.encoding = "utf-8" if name == "utf-8-sig" else encoding
                state.evidence = evidence
                return

    def start(self, table_name: str, csv_path: Path) -> tuple[TailState, bool]:
        """追記監視を始める読み取り位置と、前回の続きから読むか(D3-03)。

        前回保存した読み取り位置があり、ファイルがその位置まで変わっていなければその
        続きから読む(停止中に追記された行も取り込む)。停止中にファイルが差し替えられて
        いれば先頭から読み直す(動いている間に差し替えられたときと同じ。主キーが既に
        ある行は読み飛ばす)。保存した位置が無ければ、今のファイル末尾から読む
        (:meth:`init`)。
        """
        path = Path(csv_path)
        state = self._resume(table_name, path)
        if state is not None:
            return state, True
        state = self.init(table_name, path)
        state.key = tail_key(table_name)
        self.cursors.save(state)
        return state, False

    def _resume(self, table_name: str, csv_path: Path) -> TailState | None:
        """保存した読み取り位置を読み込む(無ければ None)。

        ファイルがその位置までに変わっていれば、先頭から読み直す状態を返す。
        """
        path = Path(csv_path)
        key = tail_key(table_name)
        try:
            raw = self.cursors.load(table_name)
        except DBAPIError as exc:
            logger.warning("%s: 保存した読み取り位置を読めません: %s", path.name, exc)
            return None
        saved = parse_tail_cursor(raw, key)
        if saved is None:
            if raw:
                logger.warning(
                    "%s: 保存した読み取り位置の形式が違うため使いません", path.name
                )
            return None
        state, windows = saved
        if state.full_read == self._tailable():
            return None  # 文字コードの設定が変わった(読み方が違う)
        if state.full_read:
            return state
        with path.open("rb") as fh:
            st = os.fstat(fh.fileno())
            reason = restore_windows(fh, st.st_size, state, windows)
            if reason:
                logger.warning(
                    "%s: 前回の停止の後に%sため、先頭から取り込み直します"
                    "(主キーが既にある行は読み飛ばします)",
                    path.name,
                    reason,
                )
                return TailState(key=key)
            state.identity = (st.st_dev, st.st_ino)
            if state.offset:
                first = _read_at(fh, 0, min(state.offset, _TAIL_BLOCK))
                header = first[: _first_record_end(first)]
                rows, _consumed, _checked = self._tail_rows(path, header, TailState())
                if rows:
                    self._set_tail_header(table_name, path, state, rows[0])
        logger.info(
            "%s: 前回の読み取り位置(%d 行目まで取り込み済み)の続きから読みます",
            path.name,
            state.records + 1,
        )
        return state

    def append(  # noqa: C901 - 追記・差し替え・文字コードの分岐を 1 か所で追うため
        self, table_name: str, csv_path: Path, state: TailState
    ) -> int:
        """``state.offset`` 以降に追記された完全な行だけを取り込み、挿入した行数を返す。

        - 書きかけの最後の行(改行が無い・引用符が閉じていない)は取り込まず、次回に
          持ち越す(PERF-06)。
        - ファイルが小さくなった・先頭や読み取り位置の直前が変わった(ローテーション・
          差し替え)ときは先頭から読み直し、ヘッダも読み直す。主キーが既にある行は
          読み飛ばす。エディタの「保存」で別ファイルに置き換わっても、内容が続いて
          いれば続きから読む。
        - ``state`` は取り込みを確定してから進める(失敗したら次回やり直す)。
          ``state.key`` があれば、読み取り位置を取り込んだ行と同じトランザクションで
          保存する(D3-03)。
        """
        path = Path(csv_path)
        if state.key is not None:
            self.cursors.create()  # 保存先の表は取り込みのトランザクションの前に作る
        if state.full_read or not self._tailable():
            state.full_read = True
            inserted, total = self.append_since(
                table_name, path, start_row=state.records
            )
            changed = total != state.records
            state.records = total
            if changed:
                self.cursors.save(state)
            return inserted
        try:
            st = os.stat(path)
        except FileNotFoundError:
            return 0
        with path.open("rb") as fh:
            reason = self._tail_reset_reason(fh, st, state)
            if reason:
                logger.warning(
                    "%s: %sため先頭から取り込み直します(主キーが既にある行は読み飛ばします)",
                    path.name,
                    reason,
                )
                state.reset()
            elif state.identity not in (None, (st.st_dev, st.st_ino)):
                # 別のファイルに置き換わった(エディタの保存・コピーで上書き)が、読み取り
                # 位置までの内容は同じ → 続きから読む(先頭から読むと主キーの無い CSV で
                # 行が重複する)。
                logger.info(
                    "%s: ファイルが置き換わりましたが内容が続いているため、続きから読みます",
                    path.name,
                )
            state.identity = (st.st_dev, st.st_ino)
            if st.st_size <= state.offset:
                return 0
            work = replace(state)
            stats = _Stats(line=1 + work.records, hint=self.rules.new_hint(table_name))
            inserted = 0
            table = self.registry.get(table_name)
            with self.db.connect() as conn:
                limits = self._value_limits(conn, table_name)
                fh.seek(work.offset)
                carry = b""
                while True:
                    block = fh.read(_TAIL_BLOCK)
                    data = carry + block if carry else block
                    if not data:
                        break
                    cut = max(data.rfind(b"\n"), data.rfind(b"\r")) + 1
                    rows, consumed, checked = (
                        self._tail_rows(path, data[:cut], work)
                        if cut
                        else ([], 0, False)
                    )
                    if consumed:
                        if work.offset == 0 and work.header is None:
                            self._set_tail_header(table_name, path, work, rows[0])
                            rows = rows[1:]
                        if work.plan is not None and rows:
                            plan: Any = work.plan
                            if limits is not None:
                                plan = limits.guard(plan)
                            if checked:
                                plan = _CheckedPlan(plan, work.encoding or "utf-8")
                            records = _convert_rows(rows, plan, path.name, stats)
                            inserted += (
                                bulk.insert_in_chunks(
                                    conn, table, records, on_conflict="ignore"
                                )
                                or 0
                            )
                        self._advance(work, data[:consumed])
                    carry = data[consumed:]
                    if not block:
                        break
                work.records = stats.line - 1
                if work.key is not None and work.offset != state.offset:
                    self.cursors.save(work, conn)
        state.__dict__.update(work.__dict__)
        for w in _row_warnings(path, stats):
            logger.warning("%s", w)
        if stats.hint is not None:
            self.rules.warn_numeric(table_name, stats.hint.finish())
        if stats.rows:
            logger.info(
                "appended %s: %d new rows (total %d)",
                table_name,
                inserted,
                state.records,
            )
            duplicates = stats.rows - inserted
            if duplicates:
                logger.info(
                    "%s: 主キーが既にある %d 行を読み飛ばしました",
                    path.name,
                    duplicates,
                )
        if inserted:
            self._notify_change()
        return inserted

    def _tailable(self) -> bool:
        try:
            names = self.rules.encoding_candidates()
        except CsvEncodingError:
            return False
        return csv_encoding.is_tailable(names)

    def _tail_encodings(self, state: TailState) -> list[str]:
        """追記を読む文字コードの順(今使っている文字コードが先頭)。"""
        at_start = state.offset == 0
        if self.rules.auto:
            chain = [
                "utf-8-sig" if at_start else "utf-8",
                *self.rules.encoding_fallback,
            ]
        elif (
            not at_start and csv_encoding.codec_name(self.rules.encoding) == "utf-8-sig"
        ):
            chain = ["utf-8"]  # BOM はファイルの先頭にしかない
        else:
            chain = [self.rules.encoding]
        if state.encoding and self.rules.auto and not at_start:
            chain = [state.encoding] + [e for e in chain if e != state.encoding]
        unique: dict[str, str] = {}
        for encoding in chain:
            unique.setdefault(csv_encoding.codec_name(encoding), encoding)
        return list(unique.values())

    def _decode_block(
        self, path: Path, data: bytes, state: TailState
    ) -> tuple[str, str, int, bool]:
        """追記の ``data``(完全な行)を読み、(文字列, 文字コード, 確かさ, 読めない行を
        含むか) を返す。

        今の文字コードで読めなければ、読めない行だけを飛ばして読む。それで読めた ASCII
        以外の行が、これまでの分も合わせて読めなかった行より多ければ(UTF-8 の CSV に
        壊れた 1 行が混じっただけ)文字コードを切り替えない(D3-01)。そうでなければ
        ほかの文字コード(``auto`` の予備)を試し、どれでも読めなければ
        :class:`CsvEncodingError`(読み取り位置は進めない)。
        """
        chain = self._tail_encodings(state)
        preferred = chain[0]
        try:
            text = data.decode(preferred)
        except UnicodeDecodeError as exc:
            error = exc
        else:
            gained = 0 if data.isascii() else 1
            return text, preferred, state.evidence + gained, False
        evidence = state.evidence + csv_encoding.line_evidence(data, preferred)
        # 同数なら、取り込み済みの行と同じ文字コードのまま読む(途中から別の文字コードで
        # 読むとテーブルの中で文字化けした行と正しい行が混ざる)。
        if evidence > 0 or (evidence == 0 and state.evidence > 0):
            return data.decode(preferred, "surrogateescape"), preferred, evidence, True
        for encoding in chain[1:]:
            try:
                text = data.decode(encoding)
            except UnicodeDecodeError:
                continue
            return text, encoding, 0 if data.isascii() else 1, False
        raise self.rules.encoding_error(path, error)

    def _tail_rows(
        self, path: Path, data: bytes, state: TailState
    ) -> tuple[list[list[str]], int, bool]:
        """完全な行で終わる ``data`` をデコードして行に分ける。

        戻り値は (行, 消費バイト数, 読めない行(:class:`_BadRow`)を含むか)。行の中の NUL
        は取り除く(電源断で 0 埋めになった部分 — D3-09)。
        """
        text, encoding, evidence, checked = self._decode_block(path, data, state)
        if "\x00" in text:
            text = text.replace("\x00", "")
        try:
            rows, consumed = _parse_complete(data, len(data), text)
        except csv.Error:
            rows, consumed = _parse_complete_safe(data, len(data), text)
            checked = True
        if checked:
            message = _undecodable_message(encoding)
            rows = [
                (
                    _BadRow(message)
                    if type(row) is not _BadRow
                    and any(map(csv_encoding.has_escaped, row))
                    else row
                )
                for row in rows
            ]
        if consumed:
            name = csv_encoding.codec_name(encoding)
            state.encoding = "utf-8" if name == "utf-8-sig" else encoding
            state.evidence = evidence
            if self.rules.is_fallback(encoding):
                self.rules.warn_once(
                    ("encoding", str(path)), self.rules.fallback_message(path, encoding)
                )
        return rows, consumed, checked

    def _set_tail_header(
        self, table_name: str, path: Path, state: TailState, header: list[str]
    ) -> None:
        plan = self.rules.converter(table_name).header_plan(header)
        state.header = list(header)
        state.plan = plan
        for cell, column in plan.renamed.items():
            logger.info(
                "%s: 列名 '%s' を '%s' として取り込みます", path.name, cell, column
            )
        pk = self.rules.config.tables[table_name].primary_key
        missing = [col for col in plan.missing if col != pk]
        if missing:
            logger.warning(
                "%s: config.py の列 %s が CSV のヘッダにありません(空のまま取り込みます)%s",
                path.name,
                ", ".join(missing),
                _did_you_mean(plan, missing),
            )

    @staticmethod
    def _advance(state: TailState, consumed: bytes) -> None:
        state.offset += len(consumed)
        if len(state.head) < _WINDOW:
            state.head = (state.head + consumed)[:_WINDOW]
        state.tail = (state.tail + consumed)[-_WINDOW:]

    @staticmethod
    def _tail_reset_reason(fh, st: os.stat_result, state: TailState) -> str | None:
        """読み取り位置が使えなくなった理由(使えるなら None)。"""
        if state.offset == 0:
            return None
        if st.st_size < state.offset:
            return "ファイルが小さくなった"
        if state.head and _read_at(fh, 0, len(state.head)) != state.head:
            return "ファイルが差し替えられた"
        if state.tail and (
            _read_at(fh, state.offset - len(state.tail), len(state.tail)) != state.tail
        ):
            return "ファイルが書き換えられた"
        return None
