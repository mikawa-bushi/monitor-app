"""``serve``: CSV を置いたフォルダから、設定ファイルなしでダッシュボードを起動する。

CSV のデータから列の型・主キー・グラフを推論し(:mod:`monitor_app.settings.infer`)、
SQLite(既定は終了時に消える一時ファイル)へ取り込んで Web サーバーを起動する。
CSV の変更はフォルダ監視で自動的に取り込む(``--append`` なら追記された行だけ)。
``--write-config`` で推論した設定を config.py に書き出せば、通常の ``runserver`` の
運用へそのまま移れる。

CSV の文字コードは取り込みがファイルごとに判別する(``MONITOR_CSV_ENCODING=auto``)。
``--append`` では、起動前の取り込みの読み取り位置をフォルダ監視が引き継ぐため、起動の
途中に追記された行も取りこぼさない。

画面で変えた設定は、DB が一時ファイルのときも、利用者のフォルダのファイルに残す。CSV から
読み直せるデータと違い、消えると作り直すしかないため。
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys
import tempfile
from argparse import ArgumentParser
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from . import server as _server
from ._common import fail, load_settings, sqlite_url
from ._errors import echo
from .data import run_csv_import

if TYPE_CHECKING:
    from fastapi import FastAPI

    from ..services.importer import ImportReport
    from ..services.ingest_watcher import IngestWatcher
    from ..settings.infer import InferredProject
    from ..settings.runtime import AppSettings

#: 一時ファイルの DB を置くディレクトリ名の接頭辞。
TEMP_PREFIX = "monitor-app-serve-"
#: 一時ファイルの DB のファイル名。
TEMP_DB_NAME = "serve.db"
#: フォルダ監視の間隔(秒)。MONITOR_INGEST_INTERVAL を設定していればそちらを使う。
WATCH_INTERVAL = 1.0
#: 取り込みの警告を表示する件数の上限(テーブルごと)。
MAX_IMPORT_WARNINGS = 5


def _default_path() -> Path:
    csv_dir = Path("csv")
    return csv_dir if csv_dir.is_dir() else Path(".")


def inference_encodings(base: AppSettings) -> tuple[str, ...]:
    """推論で試す文字コード(MONITOR_CSV_ENCODING を指定していればそれだけ)。

    ``auto`` の順序と別名のまとめ方は取り込みと同じ(:mod:`monitor_app.services.csv_encoding`)。
    使えない名前は最後に残す(推論が「文字コード '…' は使えません」と知らせる)。
    """
    from ..services import csv_encoding

    chosen = base.csv_encoding
    if "csv_encoding" in base.model_fields_set and not csv_encoding.is_auto(chosen):
        return (chosen,)
    fallback = base.csv_encoding_fallback
    known = csv_encoding.candidates(csv_encoding.AUTO, fallback, strict=False)
    unknown = [
        name
        for name in csv_encoding.split_encodings(fallback)
        if not csv_encoding.is_known(name)
    ]
    return tuple(dict.fromkeys([*known, *unknown]))


def _serve_settings(
    base: AppSettings,
    project: InferredProject,
    database_url: str,
    *,
    append: bool,
    watch: bool,
    host: str,
    port: int,
) -> AppSettings:
    """serve 用の実行時設定(.env / MONITOR_* の値に、serve が決める値を上書きする)。

    CSV の文字コード(MONITOR_CSV_ENCODING、既定は auto)はそのまま使う。取り込みが
    ファイルごとに判別するため、UTF-8 と cp932 の CSV が混在していてもよい。
    """
    from ..settings.runtime import AppSettings

    overrides: dict = {
        "database_url": database_url,
        "csv_dir": project.csv_dir,
        "ingest_watch": watch,
        "ingest_mode": "append" if append else "replace",
        "host": host,
        "port": port,
    }
    if "ingest_interval" not in base.model_fields_set:
        overrides["ingest_interval"] = WATCH_INTERVAL
    return AppSettings(**overrides)


def _state_dir() -> Path:
    """利用者ごとのデータを置くフォルダ(OS の慣習に合わせる)。"""
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        root = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(root) / "monitor-app" / "serve"


def _settings_file(project: InferredProject, targets: list[Path]) -> Path | None:
    """画面で変えた設定を残すファイル。書き込める場所が無ければ None。

    同じ CSV で起動し直せば同じファイルになる。フォルダを指定したときは、CSV を足しても
    変わらない。ファイルを選んで指定したときは、選んだ組ごとに分ける(選ばなかった CSV への
    変更を、次の保存で失わないように)。
    """
    chosen = [] if any(t.is_dir() for t in targets) else [f.path for f in project.files]
    key = "\n".join([str(project.csv_dir.resolve()), *sorted(p.name for p in chosen)])
    name = hashlib.sha256(key.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    try:
        path = _state_dir() / f"{name}.json"
        if path.exists():
            return path  # 書けなくなっていても、前に変えた設定は使う
        existing = next((p for p in path.parents if p.exists()), None)
    except (OSError, RuntimeError):  # ホームのフォルダが分からない・見られない
        return None
    usable = existing and existing.is_dir() and os.access(existing, os.W_OK)
    return path if usable else None


def _encoding_label(encoding: str) -> str:
    from ..services.csv_encoding import label

    return label(encoding)


def print_inferred_project(project: InferredProject) -> None:
    """推論した設定(ファイル → テーブル・列の型・主キー・グラフ・注意)を表示する。"""
    echo(
        f"CSV {len(project.files)} ファイルから設定を推論しました: {project.csv_dir}",
        bold=True,
    )
    for item in project.files:
        echo(
            f"  {item.path.name} → テーブル {item.table}"
            f"({_encoding_label(item.encoding)}・{item.rows_label})"
        )
        columns = ", ".join(
            f"{name}:{logical}" for name, logical in item.columns.items()
        )
        echo(f"    列: {columns}")
        auto = "(自動採番)" if item.synthetic_pk else ""
        echo(f"    主キー: {item.primary_key}{auto}")
        if item.chart_y:
            kind = "棒" if item.chart_type == "bar" else "折れ線"
            echo(f"    グラフ: {kind} x={item.chart_x} / y={', '.join(item.chart_y)}")
        for note in item.notes:
            echo(f"    注意: {note}", color="yellow")
    for note in project.notes:
        echo(f"  注意: {note}", color="yellow")


def _write_config(path: Path, project: InferredProject) -> None:
    """推論した設定を config.py として書き出す(既存のファイルは上書きしない)。"""
    from ..settings.infer import render_config_py

    text = render_config_py(project)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as fh:
            fh.write(text)
    except FileExistsError:
        fail(
            f"{path} は既に存在するため書き出しません(上書きはしません)",
            "別のファイル名を --write-config に指定してください",
        )
    except OSError as exc:  # 書き込み権限が無い・フォルダの名前と重なる など
        fail(
            f"{path} に書き出せません: {exc.strerror or exc}",
            "書き込みできる場所のファイル名を --write-config に指定してください",
        )
    echo(f"✅ 設定を書き出しました: {path}", color="green")
    echo(
        f"   この設定で運用するには、.env に MONITOR_CSV_DIR={project.csv_dir} を書き、"
        f"monitor-app runserver --config {path} --import-csv-if-empty で起動します"
    )


@contextmanager
def _db_errors_explained(*, reuse: bool, db_path: Path | None) -> Iterator[None]:
    """--db のファイルを使えないときは、直し方を示して終える。

    ``db_path`` は --db で指定されたファイル(一時ファイルの DB なら None)。
    """
    from sqlalchemy.exc import OperationalError

    try:
        yield
    except OperationalError as exc:
        detail = str(exc.orig).lower()
        if reuse and "no column" in detail:
            fail(
                f"--db のファイルの表が、今の CSV の列と合いません: {exc.orig}",
                "別の CSV から作ったファイルです。別のファイル名を --db に指定するか、"
                "ファイルを削除してから起動してください",
            )
        if db_path is not None and "unable to open database file" in detail:
            fail(
                f"--db のファイルを開けません: {db_path}",
                "書き込みできるフォルダのファイル名を --db に指定してください",
            )
        raise


def _append_watcher(app: FastAPI) -> IngestWatcher:
    from ..services.ingest_watcher import IngestWatcher

    return next(
        task
        for task in app.state.services.background_tasks
        if isinstance(task, IngestWatcher)
    )


def _print_appended(counts: dict[str, int | None]) -> None:
    """``--append`` の起動前の取り込み(:meth:`IngestWatcher.import_existing`)の結果。"""
    for table, inserted in counts.items():
        if inserted is None:
            echo(
                f"  取り込み {table}: 既存の行を残し、CSV の末尾から追記を取り込みます"
            )
        else:
            echo(f"  取り込み {table}: {inserted:,} 行")


def _shown_warnings(report: ImportReport) -> set[str]:
    """:func:`_print_import` が表示する警告(テーブルごとに先頭の MAX_IMPORT_WARNINGS 件)。"""
    return {
        warning
        for result in report.results
        for warning in result.warnings[:MAX_IMPORT_WARNINGS]
    }


def _print_import(report: ImportReport) -> None:
    for result in report.results:
        echo(
            f"  取り込み {result.table}: {result.inserted:,} 行 (skip {result.skipped})"
        )
        for warning in result.warnings[:MAX_IMPORT_WARNINGS]:
            echo(f"    ⚠️  {warning}", color="yellow")
        rest = len(result.warnings) - MAX_IMPORT_WARNINGS
        if rest > 0:
            echo(f"    ⚠️  ほか {rest} 件の警告", color="yellow")


class _HoldRecords(logging.Filter):
    """ロガーに届いたレコードを出さずに溜める(:func:`_summary_replaces_import_logs`)。"""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def filter(self, record: logging.LogRecord) -> bool:
        self.records.append(record)
        return False


@contextmanager
def _summary_replaces_import_logs() -> Iterator[set[str]]:
    """起動前の取り込みのログのうち、要約(:func:`_print_import`)に出す警告を出さない。

    取り込みは文字コードの判別(cp932 で読んだ、など)・見出しの対応付けを警告として
    ログに残し、同じ文を結果にも積む。serve は結果を要約に表示するため、そのままだと
    同じ文が 2 回並ぶ。取り込みの間は取り込みのログを溜め、終わったら、要約に出す文
    (``yield`` した集合に呼び出し側が入れる)と同じもの以外を元の順に出す。サーバーの
    動作中の取り込み(フォルダ監視)のログはこれまでどおり出る。
    """
    logger = logging.getLogger("monitor_app.importer")
    held = _HoldRecords()
    shown: set[str] = set()
    logger.addFilter(held)
    try:
        yield shown
    finally:
        logger.removeFilter(held)
        for record in held.records:
            if record.getMessage() not in shown:
                logger.handle(record)


def serve_arguments(parser: ArgumentParser) -> None:
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="CSV ファイル(同じフォルダのもの)かフォルダ。"
        "既定: ./csv があればそこ、なければ現在のフォルダ",
    )
    _server.address_arguments(parser)
    parser.add_argument(
        "--db",
        type=Path,
        metavar="FILE",
        help="データを保存する SQLite ファイル(既定: 一時ファイル。終了時に削除)",
    )
    parser.add_argument(
        "--append",
        action="store_true",
        help="CSV に追記された行だけを取り込む(ログ・計測値など追記される CSV 向け)",
    )
    parser.add_argument(
        "--no-watch",
        action="store_true",
        help="CSV の変更を監視しない(起動時に 1 回だけ取り込む)",
    )
    parser.add_argument(
        "--write-config",
        type=Path,
        metavar="FILE",
        help="推論した設定を config.py として書き出す(既存のファイルは上書きしない)",
    )
    parser.add_argument(
        "--open",
        dest="open_browser",
        action="store_true",
        help="起動したらブラウザで開く",
    )


def serve(
    paths: list[Path],
    host: str | None,
    port: int | None,
    db: Path | None,
    append: bool,
    no_watch: bool,
    write_config: Path | None,
    open_browser: bool,
) -> None:
    """設定ファイルなしで、CSV からダッシュボードを起動する(型・グラフを自動推論)。"""
    from ..main import create_app, warn_about_unknown_env_keys
    from ..settings.infer import InferError, infer_project

    base = load_settings()
    warn_about_unknown_env_keys(base)
    targets = paths or [_default_path()]
    try:
        project = infer_project(
            targets, encodings=inference_encodings(base), bound_all_views=append
        )
    except InferError as exc:
        fail(
            str(exc),
            "CSV のあるフォルダかファイルを指定してください(例: monitor-app serve data)。"
            "設定なしで画面を見るには monitor-app demo",
        )
    print_inferred_project(project)
    if write_config is not None:
        _write_config(write_config, project)

    host = host or base.host
    port = port or base.port
    _server.check_port(port)
    # 取り込みの前に確かめ、二重起動で稼働中の DB を置き換えないようにする。
    _server.ensure_port_available(host, port)

    with _server.serving_session() as session:
        if db is None:
            workdir = Path(
                session.enter_context(
                    tempfile.TemporaryDirectory(
                        prefix=TEMP_PREFIX, ignore_cleanup_errors=True
                    )
                )
            )
            db_path = workdir / TEMP_DB_NAME
            database_url = sqlite_url(db_path)
            reuse = False
            settings_file = _settings_file(project, targets)
        else:
            settings_file = None  # --db のファイルに残る
            db_path = db.expanduser().resolve()
            database_url = sqlite_url(db_path)
            if db_path.is_dir():
                fail(f"--db にはファイル名を指定してください(フォルダです): {db_path}")
            try:
                db_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                fail(
                    f"--db のフォルダを作れません: {db_path.parent}"
                    f"({exc.strerror or exc})"
                )
            reuse = db_path.exists()
        settings = _serve_settings(
            base,
            project,
            database_url,
            append=append,
            watch=not no_watch,
            host=host,
            port=port,
        )
        explained = _db_errors_explained(
            reuse=reuse, db_path=None if db is None else db_path
        )
        if append and not no_watch:
            # 追記の監視: 起動前の取り込みを監視の読み取り位置つきで行い、監視が
            # その続きから読む(起動の途中に追記された行も取りこぼさない)。既存の
            # DB の行のあるテーブルは取り込み済みとみなす(重複させない)。
            with explained:
                app = create_app(project.config, settings, settings_file=settings_file)
                session.callback(app.state.services.close)
                counts = _append_watcher(app).import_existing()
            _print_appended(counts)
        else:
            # --append で既存の DB を使うときは、空のテーブルにだけ取り込む(重複させない)。
            with explained, _summary_replaces_import_logs() as shown:
                report = run_csv_import(
                    settings, project.config, only_empty=append and reuse
                )
                shown.update(_shown_warnings(report))
            _print_import(report)
            app = create_app(project.config, settings, settings_file=settings_file)
            session.callback(app.state.services.close)

        if db is None:
            where = "一時ファイル(終了時に削除。残すには --db FILE)"
        else:
            where = str(db_path)
        echo(f"  データ: {where}")
        if settings_file is not None:
            echo(
                "  画面で変えた設定: 次に同じ CSV で起動したときも使います"
                f"({settings_file})"
            )
        elif db is None:
            echo("  画面で変えた設定: 終了時に消えます(残すには --db FILE)")
        if not no_watch:
            mode = "追記された行だけ" if append else "変更されたファイルを置き換えて"
            echo(f"  CSV の変更を監視し、{mode}取り込みます")
        session.serve(app, settings, host, port, open_browser=open_browser)
