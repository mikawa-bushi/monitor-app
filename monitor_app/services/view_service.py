"""ビュー(表示用ビュー)の実行。生 SQL を読み取り専用接続で実行する。

結果は :class:`ViewSnapshot`(行データ・その JSON・JSON のハッシュ)として
:class:`ViewCache`(任意)で共有し(#18)、SSE・ダッシュボード・アラート評価による
同一ビューの多重クエリを 1 回にまとめる。JSON への変換もスナップショットごとに
1 回だけ行い、GET・一括取得・SSE が同じバイト列を使う。``limit``/``offset`` で
行数を絞れ(#17)、``ViewDef.max_rows`` で返す行数に上限を設けられる。
"""

from __future__ import annotations

import functools
import gzip
import hashlib
import itertools
import logging
import re
import threading
import time
from collections.abc import Callable, Hashable, Mapping, Sequence
from contextlib import AbstractContextManager
from typing import Any

from pydantic_core import PydanticSerializationError, to_json
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..db import errors as db_errors
from ..db.engine import Database
from ..db.gate import fetch_all, fetch_gate
from ..exceptions import (
    DatabaseUnavailableError,
    QueryExecutionError,
    ViewNotFoundError,
)
from ..settings.declarative import MonitorConfig, ViewDef
from .view_cache import Flight, ViewCache

logger = logging.getLogger("monitor_app.views")

#: いくつものビューを順に読むとき、1 つが終わるのを待って、次へ進むまでの秒数。
PATIENCE = 5.0
#: 終わらないビューがあったときに、残りを待つ秒数(同じ表を読むビューは、続けて終わらない)。
IMPATIENCE = 0.5

#: 上限(``max_rows``)のないビューがこの行数を超えたら 1 度だけ警告する。
LARGE_VIEW_ROWS = 50_000

#: 時刻・乱数に依存する SQL(データが変わらなくても結果が変わる)を見分ける。
#: 誤って当てはまっても従来どおりの TTL で判定するだけなので、広めに拾う。
_TIME_RELATIVE_RE = re.compile(
    r"""
    \bnow\b                                            # now() / 'now'
    | '(?:today|tomorrow|yesterday)'                   # PostgreSQL の日付の特殊値
    | \bcurrent_(?:date|time|timestamp)\b
    | \blocaltime(?:stamp)?\b
    | \b(?:utc_(?:date|time|timestamp)|sysdate|curdate|curtime)\b
    | \b(?:clock|statement|transaction)_timestamp\b | \btimeofday\b
    | \b(?:random|randomblob|rand|uuid|uuid_generate_v\d|gen_random_uuid|newid)\s*\(
    | \b(?:date|time|datetime|julianday|unixepoch|unix_timestamp)\s*\(\s*\)
    | \bstrftime\s*\(\s*'[^']*'\s*\)                   # 時刻を省略した strftime('%s')
    | \bage\s*\(                                       # PostgreSQL の age(ts) は今日が基準
    """,
    re.IGNORECASE | re.VERBOSE,
)


def subquery(query: str) -> str:
    """行数を絞れる形に包んだ SQL。

    ``)`` の前の改行は、``--`` のコメントで終わるクエリのため(``)`` もコメントになる)。
    """
    return f"SELECT * FROM ({query}\n) AS _sub"


#: スナップショットの通し番号(計算を始めた順)。アラートが古いデータで評価し直さない
#: ための順序付けに使う。
_snapshot_seq = itertools.count(1)
#: スナップショットの推定メモリ ÷ JSON のバイト数。行の dict と値のオブジェクトが
#: JSON の 8〜9 倍ほどを使う(計測値。JSON のバイト列自体を含む)。
MEMORY_PER_JSON_BYTE = 9
#: ページ(``limit`` 付き)の結果を保存する上限 = キャッシュの上限 ÷ この値。
#: クライアントが決める ``limit``/``offset`` の組み合わせで大きなページを次々に
#: 求められても、よく使う全データのスナップショットを追い出さないため。
PAGE_SHARE = 16


@functools.lru_cache(maxsize=1024)
def is_time_relative(sql: str) -> bool:
    """SQL が現在時刻や乱数に依存するか(キャッシュの判定を TTL に限るため)。"""
    return _TIME_RELATIVE_RE.search(sql) is not None


def dumps(value: Any) -> bytes:
    """API 応答と同じ規則で JSON のバイト列にする。

    FastAPI の ``response_model`` と同じ pydantic-core の変換を使うため、
    PostgreSQL / MySQL が返す ``Decimal``・日時・``timedelta``・``bytes``・UUID なども
    GET と同じ表記になる。NaN / Infinity は null、未知の型は ``str()`` で表す。
    """
    try:
        return to_json(value, inf_nan_mode="null", fallback=str)
    except PydanticSerializationError:
        # UTF-8 として読めない bytes(BLOB)など。表示用に base64 で表す。
        return to_json(value, inf_nan_mode="null", fallback=str, bytes_mode="base64")


def no_answer(view_name: str, seconds: float) -> QueryExecutionError:
    return QueryExecutionError(
        f"ビュー '{view_name}': {seconds:g} 秒たっても応答がありません"
    )


class ViewSnapshot:
    """ビュー 1 回分の計算結果。キャッシュで全クライアントが共有する(変更しないこと)。

    ``payload`` は ``alerts`` を除く応答の辞書、``json`` はそれを 1 回だけ JSON に
    したバイト列、``digest`` は ``json`` の SHA-256(内容が変わったかの判定に使う)。
    """

    __slots__ = (
        "payload",
        "json",
        "digest",
        "seq",
        "_text",
        "_gzip",
        "_gzip_lock",
        "nbytes",
    )

    def __init__(self, payload: dict[str, Any], *, seq: int | None = None) -> None:
        self.payload = payload
        self.json = dumps(payload)
        self.digest = hashlib.sha256(self.json).hexdigest()
        self.seq = next(_snapshot_seq) if seq is None else seq
        self._text: tuple[bytes, str] | None = None
        self._gzip: tuple[bytes, bytes] | None = None
        self._gzip_lock = threading.Lock()
        #: 推定メモリ(バイト)。キャッシュの上限(``MONITOR_VIEW_CACHE_MAX_MB``)の計算に使う。
        #: gzip 済みの本文(:meth:`gzip_body`。JSON の 1/7 ほど)もこの見積もりの余裕に収まる。
        self.nbytes = len(self.json) * MEMORY_PER_JSON_BYTE

    @property
    def rows(self) -> list[dict[str, Any]]:
        return self.payload["data"]

    def body(self, alerts_json: bytes) -> bytes:
        """``alerts`` を末尾に足した応答の JSON(``{..., "alerts": [...]}``)。"""
        return b"".join((memoryview(self.json)[:-1], b',"alerts":', alerts_json, b"}"))

    def text(self, alerts_json: bytes) -> str:
        """:meth:`body` の文字列版(SSE 用)。同じアラートなら全クライアントで共有する。"""
        cached = self._text
        if cached is not None and cached[0] == alerts_json:
            return cached[1]
        value = self.body(alerts_json).decode("utf-8")
        self._text = (alerts_json, value)
        return value

    def gzip_body(self, alerts_json: bytes, compresslevel: int) -> bytes:
        """:meth:`body` を gzip にしたもの。同じアラートなら全クライアントで共有する(#D2-01)。

        圧縮ミドルウェアは要求のたびに本文を圧縮し直すため、キャッシュから返す大きな
        ビュー(10 万行・13 MB で約 80 ミリ秒)では時間の大半が圧縮になる。スナップショット
        ごとに 1 回だけ圧縮し、同時に来た要求は最初の 1 回の結果を待って使う。
        """
        cached = self._gzip
        if cached is not None and cached[0] == alerts_json:
            return cached[1]
        with self._gzip_lock:
            cached = self._gzip
            if cached is not None and cached[0] == alerts_json:
                return cached[1]
            value = gzip.compress(
                self.body(alerts_json), compresslevel=compresslevel, mtime=0
            )
            self._gzip = (alerts_json, value)
            return value


class ViewService:
    def __init__(
        self,
        config: MonitorConfig,
        db: Database,
        cache: ViewCache | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.cache = cache if cache is not None else ViewCache(0)
        #: SQL が失敗しているビュー(名前, 先頭だけなら行数)。:meth:`log_failure` を参照。
        self._failing: set[tuple[str, int | None]] = set()
        self._warned_large: set[str] = set()
        self._warn_lock = threading.Lock()

    # ------------------------------------------------------------------
    # クエリの組み立てと実行
    # ------------------------------------------------------------------
    @staticmethod
    def _bounds(
        max_rows: int | None, limit: int | None, offset: int
    ) -> tuple[int | None, int]:
        """実際に使う (LIMIT, OFFSET)。None は「行数を絞らない」。

        ``max_rows`` はクエリ結果の先頭 ``max_rows`` 行をビューとみなす上限で、
        ``limit``/``offset`` のページはその範囲の中で切り出す。``limit`` が無いときは
        従来どおり ``offset`` を使わない。
        """
        if limit is None:
            return max_rows, 0
        offset = max(offset, 0)
        if max_rows is not None:
            limit = max(min(limit, max_rows - offset), 0)
        return limit, offset

    def _fetch(
        self, sql: str, head: int | None
    ) -> tuple[list[str], Sequence[Sequence[Any]]]:
        """読み取り専用接続で実行し、(列名, 行のタプル) を返す。

        ``head`` があれば、先頭からその行数だけを読む。
        """
        connected = False
        try:
            with self.db.readonly() as conn:
                connected = True
                result = conn.execute(text(sql))
                columns = list(result.keys())
                # 実行はゲートの外、行の取り出しはゲートの中で 1000 行ずつ(GIL コンボイ対策)。
                if head is None:
                    rows = fetch_all(result, self.db)
                else:
                    with fetch_gate(self.db):
                        rows = result.fetchmany(head)
                    result.close()
        except SQLAlchemyError as exc:
            # 例外だけでは見分けられない: 行を取り出す途中の SQL の誤り(2 行目の JSON が
            # 壊れているなど)も、接続の失敗と同じ形の例外になる。
            if connected and db_errors.classify(exc) != db_errors.BUSY:
                raise
            raise DatabaseUnavailableError(
                "データベースに接続できないか、ロックの待ち時間が切れました"
            ) from exc
        return columns, rows

    def _compute_snapshot(
        self,
        view_name: str,
        vdef: ViewDef,
        limit: int | None,
        offset: int,
        head: int | None,
    ) -> ViewSnapshot:
        """クエリを実行してスナップショットを作る。キャッシュの計算関数。"""
        seq = next(_snapshot_seq)  # データを読む前に採番する(読んだ時点の順序)
        eff_limit, eff_offset = self._bounds(vdef.max_rows, limit, offset)
        sql = vdef.query
        if eff_limit is not None:
            # 任意クエリを副問い合わせで包んで行数を絞る(#17)。数はパラメータにしない
            # (pg8000 は、パラメータがあると、SQL の中の余りの演算子 % を受け付けない)。
            sql = f"{subquery(sql)} LIMIT {eff_limit} OFFSET {eff_offset}"

        try:
            columns, raw = self._fetch(sql, head)
        except SQLAlchemyError as exc:
            raise QueryExecutionError(
                f"ビュー '{view_name}' のクエリ実行に失敗しました"
            ) from exc
        if limit is None:
            self._failing.discard((view_name, head))
        rows: list[dict[str, Any]] = [dict(zip(columns, r)) for r in raw]
        if limit is None and vdef.max_rows is None and len(rows) > LARGE_VIEW_ROWS:
            self._warn_large(view_name, len(rows))

        cell_styles = {
            col: style.model_dump(by_alias=True, exclude_none=True)
            for col, style in vdef.styles.items()
        }
        payload = {
            "view_name": view_name,
            "title": vdef.title or view_name,
            "description": vdef.description,
            "columns": columns,
            "column_labels": dict(vdef.labels),
            "data": rows,
            "cell_styles": cell_styles,
        }
        return ViewSnapshot(payload, seq=seq)

    def log_failure(
        self, view_name: str, exc: QueryExecutionError, *, head: int | None = None
    ) -> None:
        """失敗をログに残す。同じビューの失敗は、直るまで 1 回だけ。

        画面は数秒ごとに取得し直すので、毎回残すとログがあふれる。``head`` は
        :meth:`get_snapshot` に渡したもの(先頭だけなら取れることもあるので、分けて数える)。
        """
        if (view_name, head) not in self._failing:
            self._failing.add((view_name, head))
            logger.error("%s: %s", exc.code, exc.message, exc_info=exc)

    def _warn_large(self, view_name: str, count: int) -> None:
        with self._warn_lock:
            if view_name in self._warned_large:
                return
            self._warned_large.add(view_name)
        logger.warning(
            "ビュー '%s' が %d 行を返しました。データが増えるほど表示・通信・アラート評価"
            "が遅くなります。ViewDef(max_rows=...) か、クエリの LIMIT・期間の条件で"
            "行数を絞ってください。",
            view_name,
            count,
        )

    # ------------------------------------------------------------------
    # 公開 API
    # ------------------------------------------------------------------
    def get_snapshot(
        self,
        view_name: str,
        limit: int | None = None,
        offset: int = 0,
        *,
        head: int | None = None,
        wait: bool = True,
    ) -> ViewSnapshot:
        """ビューのスナップショット(共有オブジェクト。変更しないこと)を返す。

        ``head`` を渡すと、全体を返すときと同じ SQL を実行し、先頭の ``head`` 行だけを読む
        (``limit`` は SQL を包むので、書き方によっては失敗したり、列名が変わったりする)。
        ``wait=False`` なら、ほかの呼び出しが同じビューを計算中のとき、待たずに
        :class:`~monitor_app.services.view_cache.ComputationPending` を送出する。
        """
        key, compute, options = self._plan(view_name, limit, offset, head)
        return self.cache.get_or_compute(key, compute, wait=wait, **options)

    def get_snapshots(
        self,
        heads: Mapping[str, int | None],
        seconds: float,
        *,
        retry: bool = False,
    ) -> dict[str, ViewSnapshot | QueryExecutionError]:
        """ビューを順に読み、スナップショットか、読めなかった理由を返す。

        ``heads`` は、ビュー名と、:meth:`get_snapshot` に渡す ``head``。定義に無い名前は
        無視する。SQL のいつまでも終わらないビューがあっても、残りを返す: 少し待って終わら
        なければ、残したまま次を読み、最後に、始めから ``seconds`` 秒までは待つ。前回も
        読めなかったビューは、最後には待たない(``retry=True`` なら、初めてのときと同じに待つ)。
        """
        deadline = time.monotonic() + seconds
        flights: dict[str, Flight] = {}
        patience = PATIENCE
        for name, head in heads.items():
            try:
                key, compute, options = self._plan(name, None, 0, head)
            except ViewNotFoundError:
                continue
            flight = flights[name] = self.cache.begin(key, compute, **options)
            failing = not retry and (name, head) in self._failing
            if not flight.done.wait(IMPATIENCE if failing else patience):
                patience = IMPATIENCE
            elif isinstance(flight.error, DatabaseUnavailableError):
                flight.outcome()  # 残りのビューも同じだけ待って失敗するので、ここで送出する

        results: dict[str, ViewSnapshot | QueryExecutionError] = {}
        for name, flight in flights.items():
            # ここまでの間に前の実行が終わって読めていれば、待つ(遅いだけのビューが元に戻る)
            failing = not retry and (name, heads[name]) in self._failing
            left = 0 if failing else max(deadline - time.monotonic(), 0)
            try:
                if not flight.done.wait(left):
                    raise no_answer(name, seconds)
                results[name] = flight.outcome()
            except DatabaseUnavailableError:
                raise
            except QueryExecutionError as exc:
                self.log_failure(name, exc, head=heads[name])
                results[name] = exc
        return results

    def _plan(
        self, view_name: str, limit: int | None, offset: int, head: int | None
    ) -> tuple[Hashable, Callable[[], ViewSnapshot], dict[str, Any]]:
        """共有キャッシュに渡すもの(キー、計算、そのほかの引数)。"""
        # 定義は 1 回だけ読む(画面で設定を変えて差し替えても、計算中の定義は変わらない)
        vdef = self.config.views.get(view_name)
        if vdef is None:
            raise ViewNotFoundError(f"ビュー '{view_name}' は定義されていません")
        if limit is None:
            offset = 0  # limit が無ければ offset は使わない(同じキャッシュを共有する)

        def compute() -> ViewSnapshot:
            return self._compute_snapshot(view_name, vdef, limit, offset, head)

        def turn() -> AbstractContextManager[None]:
            return self.db.running.turn(vdef.query, f"ビュー '{view_name}'")

        options = {"time_relative": is_time_relative(vdef.query), "turn": turn}
        max_bytes = getattr(self.cache, "max_bytes", None)
        if limit is not None and max_bytes is not None:
            page_limit = max_bytes // PAGE_SHARE
            # 大きなページは保存しない(計算中に相乗りした呼び出しには渡す)。
            options["cacheable"] = lambda snap: snap.nbytes <= page_limit
        return (view_name, limit, offset, head, vdef.query), compute, options

    def get_view(
        self, view_name: str, limit: int | None = None, offset: int = 0
    ) -> dict[str, Any]:
        """ビューの payload を返す。呼び出し側が ``alerts`` を足せるよう浅いコピー
        を返す(キャッシュ済みオブジェクトを破壊しない)。"""
        return dict(self.get_snapshot(view_name, limit, offset).payload)
