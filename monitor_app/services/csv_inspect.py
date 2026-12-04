"""CSV の点検(``monitor-app check --data``): 取り込みと同じ規則
(:class:`~monitor_app.services.csv_reading.CsvRules`)で読み、取り込んだらどうなるかを
書き込まずに調べる(D7-01, D7-02)。DB には触れない。
"""

from __future__ import annotations

import csv
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import csv_encoding
from .coercion import CoercionError
from .csv_reading import (
    _STRIP_NUL,
    CsvRules,
    _all_blank,
    _CheckedPlan,
    _KeyTracker,
    _MostlyUndecodable,
    _numbered_rows,
    _plan_key,
    _PlanMismatch,
    _read_header,
    _Stats,
)
from .csv_tail import _BadRow
from .rows import HeaderPlan
from .value_limits import ValueLimits

#: 先頭が 0 の数値(int / float として取り込むと 0 が落ちる)。
_LEADING_ZERO = re.compile(r"[+-]?0[0-9]")


@dataclass
class CsvFileCheck:
    """取り込みと同じ読み方で CSV を 1 つ調べた結果(``monitor-app check --data`` 用)。

    行番号は取り込みの警告と同じ数え方(見出しが 1 行目。空行は数えない)。値の例は
    (行番号, CSV のセルの値)。
    """

    table: str
    path: Path
    #: 取り込みが使う文字コード(見出しが無いときなどは None)。
    encoding: str | None = None
    #: ``auto`` で UTF-8 以外を使う。
    fallback: bool = False
    plan: HeaderPlan | None = None
    #: 取り込まれる行の数。
    rows: int = 0
    #: True なら先頭の ``limit`` 行だけを調べた。
    sampled: bool = False
    #: 列 → 宣言した型に変換できない最初の値。
    failures: dict[str, tuple[int, str]] = field(default_factory=dict)
    #: int / float の列 → 先頭の 0 が落ちる最初の値(``007`` など)。
    leading_zeros: dict[str, tuple[int, str]] = field(default_factory=dict)
    #: 列 → DB の列に入らない最初の値と理由(D3-06)。
    too_large: dict[str, tuple[int, str]] = field(default_factory=dict)
    #: 列名から str と推論した列のうち、値がすべて数値の列 → 勧める型(DX-08)。
    numeric: dict[str, str] = field(default_factory=dict)
    #: CSV の中で重複した主キー(値, 最初の行, 重複した行)。
    duplicate_key: tuple[Any, int, int] | None = None
    #: 文字コードとして読めないバイトを含む行 / CSV として読めない行の行番号。
    undecodable: list[int] = field(default_factory=list)
    unparsable: list[int] = field(default_factory=list)
    #: 値がすべて空のため取り込まれない行の数。
    blank: int = 0


def inspect_csv(
    rules: CsvRules,
    table: str,
    path: Path,
    *,
    limit: int | None = None,
    limits: ValueLimits | None = None,
) -> CsvFileCheck:
    """CSV を取り込みと同じ規則(文字コードの判別・見出しの対応・値の変換・読めない
    行の扱い)で読み、取り込んだらどうなるかを調べる(DB には書き込まない)。

    ``limit`` は調べるデータ行の上限(大きなファイル用)。``limits``(取り込む DB の
    列の制限)を渡すと、その列に入らない値(D3-06)も調べる。読めない CSV は
    :class:`CsvEncodingError`。
    """
    path = Path(path)
    encodings, header = rules.sniff(path)
    check = CsvFileCheck(table=table, path=path)
    if header is None:
        return check
    plan = rules.converter(table).header_plan(header)

    def attempt(encoding: str, expect: HeaderPlan | None, lossy: bool):
        result = CsvFileCheck(table=table, path=path, encoding=encoding)
        stats = _Stats()
        _inspect_rows(rules, result, stats, expect, lossy, limit, limits)
        if lossy and stats.good <= stats.bad:
            raise _MostlyUndecodable()
        return result

    check = rules.read_with_fallback(path, encodings, plan, attempt)
    check.fallback = rules.is_fallback(check.encoding or "utf-8")
    return check


def _inspect_rows(
    rules: CsvRules,
    check: CsvFileCheck,
    stats: _Stats,
    expect: HeaderPlan | None,
    lossy: bool,
    limit: int | None,
    limits: ValueLimits | None,
) -> None:
    """:func:`inspect_csv` の 1 回分の読み取り(``check`` に結果を書く)。"""
    encoding = check.encoding or "utf-8"
    table = check.table
    tdef = rules.config.tables[table]
    errors = "surrogateescape" if lossy else "strict"
    with check.path.open(newline="", encoding=encoding, errors=errors) as fh:
        reader = csv.reader(map(_STRIP_NUL, fh))
        header = _read_header(reader, check.path)
        if header is None:
            return
        plan = rules.converter(table).header_plan(header)
        if expect is not None and _plan_key(plan) != _plan_key(expect):
            raise _PlanMismatch()
        check.plan = plan
        convert = _CheckedPlan(plan, encoding, stats if lossy else None).convert
        hint = rules.new_hint(table, quiet=True)
        numeric_cells = [
            (idx, col)
            for idx, col, _conv in plan.cells
            if tdef.column_type(col) in ("int", "float")
        ]
        pk = tdef.primary_key
        keys = _KeyTracker()
        for line, raw in _numbered_rows(reader):
            if limit is not None and check.rows >= limit:
                check.sampled = True
                break
            try:
                record = convert(raw)
            except CoercionError:
                _note_failure(check, plan, line, raw)
                continue
            if not record or _all_blank(record):
                check.blank += 1
                continue
            if limits is not None:
                for col, value in record.items():
                    reason = limits.violation(col, value)
                    if reason is not None and col not in check.too_large:
                        check.too_large[col] = (line, reason)
            for idx, col in numeric_cells:
                if col in check.leading_zeros or idx >= len(raw):
                    continue
                value = raw[idx].strip()
                if value[:1] in ("0", "+", "-") and _LEADING_ZERO.match(value):
                    check.leading_zeros[col] = (line, value)
            key = record.get(pk)
            if key is not None and check.duplicate_key is None:
                first = keys.first_line(key, line)
                if first is not None:
                    check.duplicate_key = (key, first, line)
            if hint is not None and hint.active:
                hint.observe(record)
            check.rows += 1
    if hint is not None:
        check.numeric = dict(hint.finish())


def _note_failure(
    check: CsvFileCheck, plan: HeaderPlan, line: int, raw: Sequence[str]
) -> None:
    """変換できなかった行の、どの列のどの値が原因かを記録する。"""
    if type(raw) is _BadRow:
        check.unparsable.append(line)
        return
    if any(csv_encoding.has_escaped(cell) for cell in raw):
        check.undecodable.append(line)
        return
    for idx, col, conv in plan.cells:
        if col in check.failures or idx >= len(raw):
            continue
        try:
            conv(raw[idx])
        except CoercionError:
            check.failures[col] = (line, raw[idx].strip())
