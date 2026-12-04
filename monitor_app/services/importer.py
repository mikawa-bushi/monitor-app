"""CSV → DB インポート。標準ライブラリ ``csv`` を使い、スキーマの真実を
``config.py`` 側(:class:`TableDef`)に一本化する。

pandas の ``to_sql(if_exists="replace")`` のようにデータ側の推論でスキーマを
作り直さないため、宣言した型・外部キーが取り込みで失われない。

- 取り込みは 1 行ずつ変換して ``INSERT_CHUNK`` 行ごとに書き込む(ファイル全体を
  メモリに載せない — PERF-04)。全テーブルを 1 トランザクションで取り込み、途中で
  失敗すれば何も変わらない。
- モード: ``replace``(置換)/ ``append``(追記。主キーが既にある行は読み飛ばす)/
  ``if-empty``(行が 1 件も無いテーブルにだけ取り込む)。
- ヘッダを config.py の列と突き合わせ、宣言した列が丸ごと無い CSV では置換しない
  (CRIT-03)。
- 文字コード ``auto`` は UTF-8(BOM の有無は問わない)で読み、読めなければ
  ``encoding_fallback`` の文字コード(既定: cp932)で読み直す(DX-04)。UTF-8 として
  読めている CSV に壊れたバイトが混じっただけなら、その行だけを行番号つきの警告を
  残して読み飛ばす(D3-01, D3-02)。
- 行の中の NUL(電源断で末尾が 0 埋めになった SD カードなど)は取り除き、CSV として
  読めない行は読み飛ばす(D3-09)。DB の列に入らない値(PostgreSQL / MySQL では長すぎる
  文字列・範囲外の整数、SQLite では 64 ビットを超える整数)の行も同じく読み飛ばす(D3-06)。
- 追記監視(``importer.tail``)は :mod:`~monitor_app.services.csv_tail` が受け持つ。
"""

from __future__ import annotations

import csv
import logging
import os
import threading
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Column,
    MetaData,
    Table,
    bindparam,
    delete,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.exc import DBAPIError

from ..cancel import stop_scope
from ..db import bulk
from ..db import errors as db_errors
from ..db.engine import Database
from ..db.errors import CONFLICT, classify
from ..db.registry import TableRegistry
from ..exceptions import (
    ConflictError,
    InvalidPayloadError,
    MonitorAppError,
)
from ..settings.declarative import MonitorConfig
from .coercion import CoercionError
from .csv_reading import (
    _STRIP_NUL,
    IN_RESULT,
    CsvRules,
    _all_blank,
    _blank_message,
    _CheckedPlan,
    _did_you_mean,
    _KeyTracker,
    _MostlyUndecodable,
    _numbered_rows,
    _read_header,
    _Stats,
)
from .csv_tail import (
    CsvTail,
    TailCursors,
)
from .rows import HeaderPlan, normalize_name
from .value_limits import ValueLimits, reflected_limits

logger = logging.getLogger("monitor_app.importer")

#: 取り込みモード(:meth:`CsvImporter.import_all` の ``mode``)。
IMPORT_MODES = ("replace", "append", "if-empty")


def duplicates_message(name: str, count: int) -> str:
    """追記で主キーが既にあった行の知らせ(取り込み結果の警告に入る文)。"""
    return f"{name}: 主キーが既にある {count} 行を読み飛ばしました(追記)"


@dataclass
class TableImportResult:
    table: str
    inserted: int = 0
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)
    #: 追記で主キーが既にあったため読み飛ばした行数。
    duplicates: int = 0
    #: ヘッダに宣言済みの列が無いため置換しなかった(既存の行はそのまま — CRIT-03)。
    refused: bool = False
    #: 実際に読んだ文字コード(CSV が空のときなどは None)。
    encoding: str | None = None
    #: ヘッダにある config.py の列 / 無い列 / config.py に無いヘッダの列。
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    #: 表記ゆれから対応付けたヘッダの列 → config.py の列(例: ``"Name" → "name"``)。
    renamed: dict[str, str] = field(default_factory=dict)


@dataclass
class UnmatchedFile:
    """csv/ フォルダにあるが、どのテーブルにも対応しない CSV ファイル。"""

    name: str
    #: 大文字小文字・全角半角の違いだけで名前が一致するテーブル(あれば)。
    suggestion: str | None = None

    @property
    def message(self) -> str:
        if self.suggestion:
            return (
                f"{self.name}: 対応するテーブルがありません(テーブル "
                f"'{self.suggestion}' のつもりならファイル名を "
                f"{self.suggestion}.csv にしてください)"
            )
        return (
            f"{self.name}: 対応するテーブルがありません(ファイル名から拡張子を除いた"
            "部分が config.py の tables の名前と一致するファイルを取り込みます)"
        )


@dataclass
class ImportReport:
    results: list[TableImportResult] = field(default_factory=list)
    #: どのテーブルにも対応しない CSV ファイル(CRIT-03)。
    unmatched_files: list[UnmatchedFile] = field(default_factory=list)
    #: ``if-empty`` で、行が既にあるため取り込まなかったテーブル。
    skipped_tables: list[str] = field(default_factory=list)

    @property
    def total_inserted(self) -> int:
        return sum(r.inserted for r in self.results)

    @property
    def total_skipped(self) -> int:
        return sum(r.skipped for r in self.results)

    @property
    def total_duplicates(self) -> int:
        return sum(r.duplicates for r in self.results)


class _NoValidRows(Exception):
    """置換で有効行が 0 件だった(既存の行を残すためトランザクションを取り消す)。"""

    def __init__(self, source: _Source) -> None:
        super().__init__(source.table)
        self.source = source


class _SourceDbError(Exception):
    """1 つの CSV を書き込む途中で DB がエラーを返した(どの CSV の何行目付近かを持つ)。"""

    def __init__(
        self,
        source: _Source,
        error: DBAPIError,
        encoding: str,
        lossy: bool,
        produced: int | None,
    ) -> None:
        super().__init__(str(error))
        self.source = source
        self.error = error
        self.encoding = encoding
        self.lossy = lossy
        #: エラーまでに渡した行の数(書き込みの途中でなければ None)。
        self.produced = produced


@dataclass
class _Source:
    """取り込む 1 つの CSV(テーブル)の状態。"""

    table: str
    path: Path
    result: TableImportResult
    #: 試す文字コード(判別できたものから順に)。
    encodings: list[str] = field(default_factory=list)
    plan: HeaderPlan | None = None
    header_warnings: list[str] = field(default_factory=list)
    #: 型の推奨(DX-08)。やり直しても残す(同じ警告は 1 度しか作らないため)。
    notes: list[str] = field(default_factory=list)
    #: 置換で有効行が 0 件のため、既存の行を残す(#16)。
    kept: bool = False
    #: ヘッダの検査で置換を拒否した(CRIT-03)。
    refused: bool = False
    #: ``if-empty`` で、行が既にあるため取り込まない。
    not_empty: bool = False
    #: 行を書き込んだ(置換の削除を含む)。
    wrote: bool = False

    @property
    def name(self) -> str:
        return self.path.name


def _resolve_mode(keep: bool, mode: str | None) -> str:
    if mode is None:
        return "append" if keep else "replace"
    if mode not in IMPORT_MODES:
        raise ValueError(f"mode は {', '.join(IMPORT_MODES)} のいずれかです: {mode!r}")
    if keep and mode != "append":
        raise ValueError(
            "keep=True は mode='append' と同じです(ほかの mode と併用できません)"
        )
    return mode


def _same_file(a: Path, b: Path) -> bool:
    try:
        return b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


class CsvImporter:
    """csv/ フォルダの CSV をテーブルへ取り込む。

    ``encoding`` と ``encoding_fallback`` は CSV の読み方
    (:class:`~monitor_app.services.csv_reading.CsvRules`)の文字コード。``on_change`` は
    データが変わる書き込みを確定した後に呼ぶ(ビューのキャッシュを捨てるなど)。
    """

    def __init__(
        self,
        config: MonitorConfig,
        registry: TableRegistry,
        db: Database,
        csv_dir: Path,
        encoding: str = "auto",
        *,
        encoding_fallback: str | Sequence[str] | None = "cp932",
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.registry = registry
        self.db = db
        self.csv_dir = Path(csv_dir)
        self.rules = CsvRules(config, encoding, encoding_fallback=encoding_fallback)
        self.on_change = on_change
        #: テーブル → DB の列の制限(DB の列の型から 1 度だけ作る)。
        self._limits: dict[str, ValueLimits | None] = {}
        self._cursors = TailCursors(db)
        #: 追記監視(``importer.tail.start`` / ``importer.tail.append``)。
        self.tail = CsvTail(
            registry,
            db,
            self.rules,
            self._cursors,
            value_limits=self._value_limits,
            notify_change=self._notify_change,
        )

    # ------------------------------------------------------------------
    # 一括取り込み
    # ------------------------------------------------------------------
    def import_all(
        self, *, keep: bool = False, mode: str | None = None, force: bool = False
    ) -> ImportReport:
        """``csv_dir`` 内の各 CSV を、対応するテーブルへ取り込む。

        CSV のファイル名(拡張子なし)がテーブル名。``mode`` は ``"replace"``(既定。
        取り込み前に既存行を全削除)/ ``"append"``(追記。主キーが既にある行は読み
        飛ばし、テーブルごとの ``duplicates`` に数える)/ ``"if-empty"``(行が 1 件も
        無いテーブルにだけ取り込む)。``keep=True`` は ``mode="append"`` と同じ。

        全テーブルを 1 トランザクションで取り込む(途中で失敗すれば何も変わらない)。
        外部キーを強制する DB(PostgreSQL / MySQL)でも置換できるよう、削除は子の
        テーブルから、挿入は親のテーブルから行う(CRIT-01)。置換では、有効行が 0 件の
        CSV(#16)と、宣言した主キー以外の列がヘッダに丸ごと無い CSV(CRIT-03、
        ``force=True`` で強制)のテーブルは既存の行を残す。
        """
        mode = _resolve_mode(keep, mode)
        self.registry.create_all(self.db)
        report = ImportReport(unmatched_files=self.unmatched_files())
        for unmatched in report.unmatched_files:
            logger.warning("%s", unmatched.message, extra=IN_RESULT)
        sources = []
        for table_name in self.config.tables:
            csv_path = self.csv_dir / f"{table_name}.csv"
            if csv_path.exists():
                sources.append(
                    _Source(table_name, csv_path, TableImportResult(table=table_name))
                )
        changed = self._run(sources, mode, force)
        for src in sources:
            if src.not_empty:
                report.skipped_tables.append(src.table)
                continue
            report.results.append(src.result)
            if src.wrote:
                self._log_imported(src.result)
        if changed:
            self._notify_change()
        return report

    def import_table(
        self,
        table_name: str,
        csv_path: Path,
        *,
        keep: bool = False,
        mode: str | None = None,
        force: bool = False,
    ) -> TableImportResult:
        """1 テーブル分の CSV を取り込む(置換 or 追記)。

        ``keep=False``(置換)でも、有効行が 0 件のときは既存行を削除しない
        (空・破損 CSV を誤って置いたときの全消去を防ぐ — #16)。``mode`` と ``force`` は
        :meth:`import_all` と同じ。
        """
        mode = _resolve_mode(keep, mode)
        src = _Source(table_name, Path(csv_path), TableImportResult(table=table_name))
        changed = self._run([src], mode, force)
        if src.wrote:
            self._log_imported(src.result)
        if changed:
            self._notify_change()
        return src.result

    def import_tables(
        self,
        table_names: Iterable[str],
        *,
        keep: bool = False,
        mode: str | None = None,
        force: bool = False,
    ) -> list[TableImportResult]:
        """指定したテーブルの CSV(``csv_dir/<テーブル名>.csv``)だけを 1 トランザクションで
        取り込む。CSV の無いテーブルは飛ばす。``keep``・``mode``・``force`` は
        :meth:`import_all` と同じ。

        フォルダ監視(置換)で同時に変わった CSV をまとめて置き換えるのに使う。外部キーで
        参照し合うテーブルの CSV を揃えて差し替えたとき、1 つずつ置き換えると
        PostgreSQL / MySQL では途中の状態が外部キーに違反して失敗するため。
        """
        mode = _resolve_mode(keep, mode)
        sources = []
        for name in dict.fromkeys(table_names):
            if name not in self.config.tables:
                raise KeyError(name)
            path = self.csv_dir / f"{name}.csv"
            if path.exists():
                sources.append(_Source(name, path, TableImportResult(table=name)))
        changed = self._run(sources, mode, force)
        results = []
        for src in sources:
            if src.not_empty:
                continue
            results.append(src.result)
            if src.wrote:
                self._log_imported(src.result)
        if changed:
            self._notify_change()
        return results

    def unmatched_files(self) -> list[UnmatchedFile]:
        """``csv_dir`` の CSV のうち、どのテーブルにも対応しないもの(CRIT-03)。"""
        try:
            entries = sorted(
                p
                for p in self.csv_dir.iterdir()
                if p.suffix.lower() == ".csv" and p.is_file()
            )
        except OSError:
            return []
        tables = list(self.config.tables)
        by_norm = {normalize_name(t): t for t in tables}
        unmatched = []
        for path in entries:
            if path.suffix == ".csv" and path.stem in self.config.tables:
                continue
            # 大文字小文字を区別しないファイルシステム(Windows・macOS)では
            # users.csv として開けるため、取り込まれている。
            if any(_same_file(path, self.csv_dir / f"{t}.csv") for t in tables):
                continue
            unmatched.append(
                UnmatchedFile(path.name, by_norm.get(normalize_name(path.stem)))
            )
        return unmatched

    # ------------------------------------------------------------------
    # 内部: 取り込みの本体
    # ------------------------------------------------------------------
    def _run(self, sources: list[_Source], mode: str, force: bool) -> bool:
        """ヘッダを確かめてから 1 トランザクションで書き込む。データが変わったら True。"""
        for src in sources:
            self._inspect(src, mode, force)
        order = {name: i for i, name in enumerate(self.registry.dependency_order())}
        ordered = sorted(sources, key=lambda s: order[s.table])
        while True:
            try:
                return self._write(ordered, mode)
            except _NoValidRows as exc:
                # 置換で有効行が 0 件だったテーブルは既存の行を残し、取り消して
                # そのテーブル抜きでやり直す(削除済みの行を戻すため)。
                exc.source.kept = True
            except _SourceDbError as exc:
                # トランザクションを取り消してから、どの CSV の何行目かを調べて知らせる
                explained = self._explain_db_error(exc, mode)
                if explained is None:
                    raise exc.error from None
                raise explained from exc.error

    def _write(self, ordered: list[_Source], mode: str) -> bool:
        """有効な CSV を 1 トランザクションで書き込む。データが変わったら True。"""
        active = [s for s in ordered if not (s.refused or s.kept)]
        for src in active:
            src.wrote = False
            src.not_empty = False
        if mode == "replace" and active and self.db.backend == "sqlite":
            staged = self._write_staged(active, ordered)
            if staged is not None:
                return staged
        changed = False
        with self.db.write_transaction() as conn:
            if mode == "if-empty":
                for src in active:
                    table = self.registry.get(src.table)
                    if conn.execute(select(1).select_from(table).limit(1)).first():
                        src.not_empty = True
                        logger.info(
                            "skip importing %s: table already has rows", src.table
                        )
                active = [s for s in active if not s.not_empty]
            if mode == "replace":
                for src in reversed(active):
                    self._delete_all(conn, src, active, ordered)
            for src in active:
                inserted = self._write_source(conn, src, mode)
                if mode == "replace" and src.kept:
                    raise _NoValidRows(src)
                src.wrote = mode == "replace" or src.result.inserted > 0
                changed = changed or inserted > 0 or mode == "replace"
            self._cursors.forget(conn, [s.table for s in active if s.wrote])
        return changed

    def _write_staged(
        self, active: list[_Source], ordered: list[_Source]
    ) -> bool | None:
        """SQLite の置換: CSV をまず一時テーブル(TEMP)へ読み込み、本体のテーブルの
        書き込みロックは入れ替え(削除と ``INSERT … SELECT``)の間だけ取る(D4-06)。

        CSV の解析・値の変換の間(大きな CSV では数秒)もロックを持つと、その間の画面・
        API・インジェストの書き込みが busy_timeout を過ぎて失敗するため。一時テーブルは
        この接続だけのもので、本体の DB をロックしない。一時テーブルを作れない環境
        (一時ファイルの場所に書けないなど)では None を返し、従来どおり 1 つの
        書き込みトランザクションで取り込む。
        """
        with self.db.engine.connect() as conn:
            stages: dict[str, Table] = {}
            try:
                try:
                    with conn.begin():
                        for src in active:
                            stages[src.table] = _stage_table(
                                conn, self.registry.get(src.table)
                            )
                except DBAPIError as exc:
                    logger.info("一時テーブルを使わずに取り込みます: %s", exc)
                    return None
                # 1) 一時テーブルへ読み込む(本体の DB はロックしない)
                with conn.begin():
                    for src in active:
                        self._write_source(
                            conn, src, "replace", target=stages[src.table]
                        )
                replaced = [s for s in active if not s.kept]
                # 2) 入れ替える(ここだけ書き込みロックを取る)
                with conn.begin():
                    raw = conn.connection.dbapi_connection
                    if raw is not None and not getattr(raw, "in_transaction", True):
                        conn.exec_driver_sql("BEGIN IMMEDIATE")
                    targets = {
                        s.table: _main_table(self.registry.get(s.table))
                        for s in replaced
                    }
                    for src in reversed(replaced):
                        self._delete_all(
                            conn, src, replaced, ordered, table=targets[src.table]
                        )
                    for src in replaced:
                        target = targets[src.table]
                        stage = stages[src.table]
                        names = [c.name for c in target.columns]
                        conn.execute(
                            insert(target).from_select(
                                names, select(*(stage.c[n] for n in names))
                            )
                        )
                        src.wrote = True
                    self._cursors.forget(conn, [s.table for s in replaced])
            finally:
                _drop_stages(conn, stages.values())
        return bool(replaced)

    def _delete_all(
        self,
        conn,
        src: _Source,
        active: Sequence[_Source],
        ordered: Sequence[_Source],
        *,
        table: Table | None = None,
    ) -> None:
        """置換の前に ``src`` のテーブルを空にする。

        外部キーを強制する DB(PostgreSQL / MySQL)では、置き換えない子のテーブルの行が
        参照していると削除できない。ドライバの文言(SQL 入り)の代わりに、どのテーブルが
        参照していて、なぜ置き換えなかったかと対処を示す(取り込みは全て取り消す)。
        自分自身を参照する列(親子のツリー)は、MySQL が 1 行ずつ外部キーを確かめるため
        先に空にしてから削除する(D3-07)。``table`` は削除する表(既定は登録済みの表)。
        """
        if table is None:
            table = self.registry.get(src.table)
        try:
            refs = _self_references(table)
            if refs and conn.dialect.name in ("mysql", "mariadb"):
                conn.execute(
                    update(table)
                    .where(or_(*(table.c[c].is_not(None) for c in refs)))
                    .values({c: None for c in refs})
                )
            conn.execute(delete(table))
        except DBAPIError as exc:
            if classify(exc) != CONFLICT:
                raise
            raise ConflictError(self._referenced_message(src, active, ordered)) from exc

    def _referenced_message(
        self, src: _Source, active: Sequence[_Source], ordered: Sequence[_Source]
    ) -> str:
        replaced = {s.table for s in active}
        by_table = {s.table: s for s in ordered}
        children = sorted(
            {
                child.name
                for child in self.registry.tables.values()
                for fk in child.foreign_keys
                if fk.column.table.name == src.table
                and child.name not in (src.table, *replaced)
            }
        )
        reasons = []
        for name in children:
            other = by_table.get(name)
            if other is None:
                reason = "今回は置き換えていません"
            elif other.refused:
                reason = "ヘッダに列が足りないため置き換えませんでした"
            elif other.kept:
                reason = "有効行が 0 件のため置き換えませんでした"
            else:
                reason = "今回は置き換えていません"
            reasons.append(f"{name}({reason})")
        referencing = (
            "テーブル " + "、".join(reasons) + " の行"
            if reasons
            else "ほかの行(config.py に無いテーブルや同じテーブルの行を含む)"
        )
        return (
            f"{src.name}: テーブル '{src.table}' を置き換えられません。{referencing}が"
            "外部キーで参照しています。参照しているテーブルの CSV も揃えて一緒に置き換えるか"
            "(monitor-app import-csv)、追記で取り込んでください"
            "(import-csv --keep / MONITOR_INGEST_MODE=append)。データは変更していません"
        )

    def _write_source(
        self, conn, src: _Source, mode: str, *, target: Table | None = None
    ) -> int:
        """1 つの CSV を流し込む。``auto`` で読めなければ次の文字コードで読み直す。

        1 回の読み取りごとに SAVEPOINT で包み、読み直すときはこのテーブルに入れた分だけ
        取り消す。``target`` は書き込む表(既定は登録済みの表。SQLite の置換では一時
        テーブル)。
        """
        table = target if target is not None else self.registry.get(src.table)
        limits = self._value_limits(conn, src.table)

        def attempt(encoding: str, expect: HeaderPlan | None, lossy: bool):
            stats = _Stats(hint=self.rules.new_hint(src.table))
            records = self.rules.records(
                src.table,
                src.path,
                encoding,
                stats,
                expect=expect,
                lossy=lossy,
                limits=limits,
            )
            try:
                with conn.begin_nested():
                    result = self._insert(conn, table, records, mode, stats)
                    if lossy and stats.good <= stats.bad:
                        raise _MostlyUndecodable()
            except DBAPIError as exc:
                records.close()
                produced = None if stats.written else stats.rows
                raise _SourceDbError(src, exc, encoding, lossy, produced) from exc
            finally:
                records.close()
            return result, stats, encoding

        result, stats, encoding = self.rules.read_with_fallback(
            src.path, src.encodings, src.plan, attempt
        )
        inserted = stats.rows if result is None else result
        self._finish_source(src, stats, encoding, inserted, mode)
        return inserted

    def _insert(
        self, conn, table, rows: Iterator[dict[str, Any]], mode: str, stats: _Stats
    ) -> int:
        refs = _self_references(table) if mode != "append" else []
        if not refs or conn.dialect.name == "sqlite":
            if mode == "append":
                inserted = bulk.insert_in_chunks(
                    conn, table, rows, on_conflict="ignore"
                )
            else:
                inserted = bulk.insert_in_chunks(conn, table, rows)
            stats.written = True
            return inserted
        # 自分自身を参照する列(親子のツリー)は、親の行より前に子の行があっても入るよう、
        # 空にして入れてから後で埋める(外部キーを強制する DB — D3-07)。
        pk = self.registry.primary_key(table.name)
        pending: list[tuple[Any, dict[str, Any]]] = []
        inserted = bulk.insert_in_chunks(
            conn, table, _defer_refs(rows, pk, refs, pending)
        )
        stats.written = True
        if pending:
            names = {c: f"_ref_{i}" for i, c in enumerate(refs)}
            stmt = (
                update(table)
                .where(table.c[pk] == bindparam("_pk"))
                .values({c: bindparam(name) for c, name in names.items()})
            )
            it = iter(pending)
            while chunk := list(islice(it, bulk.INSERT_CHUNK)):
                conn.execute(
                    stmt,
                    [
                        {"_pk": key, **{names[c]: refs_[c] for c in refs}}
                        for key, refs_ in chunk
                    ],
                )
        return inserted

    def _finish_source(
        self, src: _Source, stats: _Stats, encoding: str, inserted: int, mode: str
    ) -> None:
        result = src.result
        result.inserted = inserted
        result.skipped = stats.skipped
        result.duplicates = stats.rows - inserted if mode == "append" else 0
        result.encoding = encoding
        result.warnings = list(src.header_warnings)
        if self.rules.is_fallback(encoding):
            message = self.rules.fallback_message(src.path, encoding)
            result.warnings.append(message)
            self.rules.warn_once(("encoding", str(src.path)), message)
        result.warnings.extend(stats.warnings)
        for message in stats.warnings:
            logger.warning("%s", message, extra=IN_RESULT)
        blank = _blank_message(src.path, stats)
        if blank:
            result.warnings.append(blank)
            logger.info("%s", blank, extra=IN_RESULT)
        if result.duplicates:
            message = duplicates_message(src.name, result.duplicates)
            result.warnings.append(message)
            logger.info("%s", message, extra=IN_RESULT)
        if stats.hint is not None:
            src.notes.extend(self.rules.warn_numeric(src.table, stats.hint.finish()))
        result.warnings.extend(src.notes)
        if stats.rows == 0 and mode != "append":
            message = self._kept_message(src.path)
            logger.warning("%s", message, extra=IN_RESULT)
            result.warnings.append(message)
            result.inserted = 0
            if mode == "replace":
                src.kept = True

    def _inspect(self, src: _Source, mode: str, force: bool) -> None:
        """文字コードを判別してヘッダを読み、config.py の列と突き合わせる。"""
        src.encodings, header = self.rules.sniff(src.path)
        src.plan = None
        src.header_warnings = []
        result = src.result
        if header is None:
            return
        plan = self.rules.converter(src.table).header_plan(header)
        src.plan = plan
        result.matched = list(plan.matched)
        result.missing = list(plan.missing)
        result.unknown = list(plan.unknown)
        result.renamed = dict(plan.renamed)
        for cell, column in plan.renamed.items():
            logger.info(
                "%s: 列名 '%s' を '%s' として取り込みます",
                src.name,
                cell,
                column,
                extra=IN_RESULT,
            )
        if plan.unknown:
            logger.info(
                "%s: config.py に無い列は取り込みません: %s",
                src.name,
                ", ".join(plan.unknown),
                extra=IN_RESULT,
            )
        pk = self.config.tables[src.table].primary_key
        missing = [col for col in plan.missing if col != pk]
        if not missing:
            return
        columns = ", ".join(missing)
        detail = _did_you_mean(plan, missing)
        if mode == "replace" and not force:
            src.refused = True
            result.refused = True
            message = (
                f"{src.name}: config.py の列 {columns} が CSV のヘッダに無いため、"
                f"置換を中止しました(既存データを保持){detail}。"
                "ヘッダの列名を config.py の columns に合わせてください"
            )
        else:
            message = (
                f"{src.name}: config.py の列 {columns} が CSV のヘッダにありません"
                f"(空のまま取り込みます){detail}"
            )
        logger.warning("%s", message, extra=IN_RESULT)
        src.header_warnings.append(message)
        result.warnings = list(src.header_warnings)

    # ------------------------------------------------------------------
    # 内部: DB のエラーの説明(D3-06, D5-08)
    # ------------------------------------------------------------------
    def _explain_db_error(
        self, exc: _SourceDbError, mode: str
    ) -> MonitorAppError | None:
        """CSV の書き込み中の DB のエラーを、ファイル名と行番号つきの説明にする。

        主キーの重複は CSV の中の重複した行を探して示す。制約違反・値の不正のほかは
        (接続断など CSV と関係ないもの)None を返し、元の例外のまま扱う。
        """
        kind = classify(exc.error)
        if kind not in (CONFLICT, db_errors.INVALID):
            return None
        src = exc.source
        undone = "取り込みは取り消しました(データは変わっていません)"
        if kind == CONFLICT and mode != "append":
            found = self._duplicate_key(src, exc.encoding, exc.lossy)
            if found is not None:
                value, first, second = found
                pk = self.config.tables[src.table].primary_key
                return ConflictError(
                    f"{src.name} {second}行目: 主キー {pk}={value!r} が {first}行目と"
                    f"重複しています。{undone}"
                )
        where = ""
        if exc.produced:
            lines = self._chunk_lines(src, exc.encoding, exc.lossy, exc.produced)
            if lines is not None and lines[0] == lines[1]:
                where = f" {lines[0]}行目"
            elif lines is not None:
                where = f" {lines[0]}〜{lines[1]}行目のどれか"
        if kind == CONFLICT:
            base = db_errors.conflict_message(exc.error)
            return ConflictError(f"{src.name}{where}: {base}。{undone}")
        base = db_errors.invalid_message(exc.error)
        return InvalidPayloadError(f"{src.name}{where}: {base}。{undone}")

    def _numbered_records(
        self, src: _Source, encoding: str, lossy: bool
    ) -> Iterator[tuple[int, dict[str, Any]]]:
        """取り込みが書き込む行を (行番号, 変換した行) で返す(エラーの説明用)。"""
        limits = self._limits.get(src.table)
        errors = "surrogateescape" if lossy else "strict"
        with src.path.open(newline="", encoding=encoding, errors=errors) as fh:
            reader = csv.reader(map(_STRIP_NUL, fh))
            header = _read_header(reader, src.path)
            if header is None:
                return
            plan: Any = self.rules.converter(src.table).header_plan(header)
            if limits is not None:
                plan = limits.guard(plan)
            convert = _CheckedPlan(plan, encoding, _Stats() if lossy else None).convert
            for line, raw in _numbered_rows(reader):
                try:
                    record = convert(raw)
                except CoercionError:
                    continue
                if record and not _all_blank(record):
                    yield line, record

    def _duplicate_key(
        self, src: _Source, encoding: str, lossy: bool
    ) -> tuple[Any, int, int] | None:
        pk = self.config.tables[src.table].primary_key
        keys = _KeyTracker()
        for line, record in self._numbered_records(src, encoding, lossy):
            key = record.get(pk)
            if key is None:
                continue
            first = keys.first_line(key, line)
            if first is not None:
                return key, first, line
        return None

    def _chunk_lines(
        self, src: _Source, encoding: str, lossy: bool, produced: int
    ) -> tuple[int, int] | None:
        """エラーになった書き込み(``INSERT_CHUNK`` 行ずつ)の最初と最後の行番号。"""
        start = (produced - 1) // bulk.INSERT_CHUNK * bulk.INSERT_CHUNK + 1
        lines: list[int] = []
        for index, (line, _record) in enumerate(
            self._numbered_records(src, encoding, lossy), start=1
        ):
            if index == start:
                lines.append(line)
            if index == produced:
                lines.append(line)
                break
        return (lines[0], lines[-1]) if lines else None

    # ------------------------------------------------------------------
    # 内部: DB の列の制限
    # ------------------------------------------------------------------
    def _value_limits(self, conn, table_name: str) -> ValueLimits | None:
        """DB の列の制限。DB の列の型から 1 度だけ作る。"""
        if table_name not in self._limits:
            self._limits[table_name] = reflected_limits(
                conn, self.registry.get(table_name)
            )
        return self._limits[table_name]

    # ------------------------------------------------------------------
    # 内部: その他
    # ------------------------------------------------------------------
    def _notify_change(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception:  # 通知の失敗で取り込みを失敗にしない
            logger.warning("取り込み後の通知(on_change)に失敗しました", exc_info=True)

    @staticmethod
    def _kept_message(csv_path: Path) -> str:
        return f"{csv_path.name}: 有効行 0 件のため置換を中止(既存データを保持)"

    @staticmethod
    def _log_imported(result: TableImportResult) -> None:
        logger.info(
            "imported %s: %d rows (skipped %d)",
            result.table,
            result.inserted,
            result.skipped,
        )


def _self_references(table) -> list[str]:
    """自分自身のテーブルを参照する外部キーの列(主キーを除く)。"""
    return [
        fk.parent.name
        for fk in table.foreign_keys
        if fk.column.table is table and not fk.parent.primary_key
    ]


def _defer_refs(
    rows: Iterable[dict[str, Any]],
    pk: str,
    refs: Sequence[str],
    pending: list[tuple[Any, dict[str, Any]]],
) -> Iterator[dict[str, Any]]:
    """自己参照の列を空にした行を返し、後で埋める値を ``pending`` に積む(D3-07)。"""
    for row in rows:
        key = row.get(pk)
        if key is not None and any(row.get(c) is not None for c in refs):
            pending.append((key, {c: row.get(c) for c in refs}))
            row = {**row, **dict.fromkeys(refs)}
        yield row


def _stage_table(conn, table: Table) -> Table:
    """``table`` と同じ列・主キーの一時テーブル(SQLite の ``temp`` スキーマ)を作る。

    名前は本体と同じにする(``temp.<名前>``。本体は ``main.<名前>`` で区別する)。
    """
    stage = Table(
        table.name,
        MetaData(),
        *(Column(c.name, c.type, primary_key=c.primary_key) for c in table.columns),
        schema="temp",
    )
    _drop_stage(conn, stage)
    stage.create(conn)
    return stage


def _drop_stage(conn, stage: Table) -> None:
    # SQLAlchemy の has_table は temp スキーマの表を見つけないため、IF EXISTS で消す
    name = conn.dialect.identifier_preparer.quote(stage.name)
    conn.exec_driver_sql(f"DROP TABLE IF EXISTS temp.{name}")


def _main_table(table: Table) -> Table:
    """一時テーブルと区別するため ``main.<名前>`` で参照する、``table`` と同じ列の表。"""
    return Table(
        table.name,
        MetaData(),
        *(Column(c.name, c.type, primary_key=c.primary_key) for c in table.columns),
        schema="main",
    )


def _drop_stages(conn, stages: Iterable[Table]) -> None:
    """一時テーブルを消す(接続はプールに戻って使い回されるため)。

    一時テーブルは本体と同じ名前のため、残ると、プールに戻った接続では名前を修飾しない
    SQL(画面・API・次の取り込み)が本体の代わりに一時テーブルを読み書きしてしまう。
    停止の指示(:class:`~monitor_app.cancel.TaskStopped`)で取り込みを打ち切った後でも
    消し、消せなければ接続ごと捨てる(一時テーブルは接続を閉じると消える)。
    """
    stages = list(stages)
    if not stages:
        return
    try:
        # 打ち切りの後片付けは、停止の指示が出ていても実行する
        with stop_scope(threading.Event()):
            if conn.in_transaction():
                conn.rollback()
            with conn.begin():
                for stage in stages:
                    _drop_stage(conn, stage)
    except BaseException as exc:
        conn.invalidate()
        if not isinstance(exc, Exception):
            raise
        logger.debug("一時テーブルを消せないため、接続を閉じます: %s", exc)
