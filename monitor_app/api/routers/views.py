"""ビュー表示エンドポイント。一括取得と SSE ストリーム。

ビューの JSON はデータが変わったときに 1 回だけ作り(:class:`ViewSnapshot`)、
GET・一括取得・SSE がそのバイト列に現在アクティブなアラートを付けて返す。
全データ(``limit`` なし)を返すときだけアラートを評価し(ページ取得の一部の行では
評価しない)、データが前回の評価から変わっていなければ評価し直さない。誰も
見ていないビューはバックグラウンドの AlertScheduler が評価する(#13)。

GET と一括取得は ``ETag`` を返し、``If-None-Match`` が一致すれば本文なしの 304 を
返す(データもアラートも変わっていないポーリングは転送量 0)。
"""

from __future__ import annotations

import csv
import functools
import hashlib
import io
import re
import unicodedata
from collections.abc import Callable
from contextvars import ContextVar
from urllib.parse import quote

import anyio
from anyio.lowlevel import RunVar
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response, StreamingResponse
from uvicorn import Server

from ...exceptions import QueryExecutionError, ViewNotFoundError
from ...security import neutralize_formula
from ...services.alert_service import AlertEngine
from ...services.view_cache import ComputationPending
from ...services.view_service import ViewService, ViewSnapshot, dumps, no_answer
from ...settings.declarative import MonitorConfig
from ...web.serving import GZIP_COMPRESSLEVEL, GZIP_MINIMUM_SIZE, accepts_gzip
from ..deps import get_alert_engine, get_config, get_view_service, require_read_auth
from ..schemas import MAX_ROWS, ViewDataResponse

router = APIRouter(prefix="/api/views", tags=["Views"])

#: ポーリングのたびに必ずサーバへ確認させる(304 で本文の再送を省く)。共有の
#: キャッシュ(プロキシ)には保存させない(閲覧を保護したデータを他の人へ渡さない — #D6-11)。
_CACHE_CONTROL = "private, no-cache"
#: 一括取得の ``head`` で返す行数(ダッシュボードの表は先頭だけを見せる)。
HEAD_ROWS = 10
#: CSV に付ける UTF-8 の BOM(Excel が UTF-8 と判別できるように)。
_BOM = "\ufeff"
#: ファイル名の ASCII 代替(filename=)に残す文字。
_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
#: SSE のフレームの計算(クエリ・JSON 化)に同時に使うスレッドの最大数。
#: AnyIO の既定のスレッド数(40)を SSE だけで使い切らないようにする: 遅いビューを
#: 大勢が購読していても、ヘルスチェックや通常の API が待たされない。
SSE_THREADS = 8
_sse_limiter: RunVar[anyio.CapacityLimiter] = RunVar("monitor_app_sse_limiter")
#: ほかの購読者が計算中のビューの完了を、スレッドを使わずに待つときの確認の間隔(秒)。
_FLIGHT_POLL = 0.05
#: その待ちの上限(秒)。超えたら通常どおり取得する(キャッシュの相乗りの待ちに任せる)。
_FLIGHT_WAIT = 30.0
#: SSE が次のデータを待つ上限(秒)。超えたら、取得できないと画面に知らせる。画面が自分で
#: 取得するときの上限(core.js の REQUEST_TIMEOUT_MS)と同じにしてある。
_FRAME_WAIT = 60.0
#: 一括取得が、終わらないビューを待つ上限(秒)。画面があきらめる前に、残りのビューを返す。
_BATCH_WAIT = 50.0
#: SSE の配信が、サーバーの停止を確かめる間隔(秒)。
_STOP_POLL = 0.5
#: 変化が無い間も SSE で何かを送る間隔(秒)。途中の機器に、使っていない接続として
#: 切られないようにする。
_PING_INTERVAL = 15.0
#: このリクエストを受けた uvicorn の Server。``request.state`` にも同じ名前で入れる。
_server: ContextVar[Server | None] = ContextVar(
    "monitor_app_uvicorn_server", default=None
)


# ---------------------------------------------------------------------------
# アラート・ETag の共通処理
# ---------------------------------------------------------------------------
def _evaluate_full(engine: AlertEngine, view_name: str, snap: ViewSnapshot) -> None:
    """全データのスナップショットでアラートを評価する(同じデータなら何もしない)。"""
    engine.evaluate_view_if_changed(view_name, snap.digest, snap.rows, version=snap.seq)


def _etag(*parts: bytes) -> str:
    """応答の内容(スナップショットのハッシュとアラート)から弱い ETag を作る。

    弱い ETag なので、圧縮ミドルウェアが本文を gzip にしても同じ値のまま使える。
    """
    return 'W/"' + hashlib.sha256(b"\x00".join(parts)).hexdigest()[:32] + '"'


def _etag_matches(header: str | None, etag: str) -> bool:
    """``If-None-Match`` が ``etag`` に一致するか(弱い比較。``*`` は常に一致)。"""
    if not header:
        return False
    opaque = etag.removeprefix("W/")
    for candidate in header.split(","):
        candidate = candidate.strip()
        if candidate == "*" or candidate.removeprefix("W/") == opaque:
            return True
    return False


def _json_or_304(
    request: Request,
    etag: str,
    body: Callable[[], bytes],
    gzip_body: Callable[[], bytes] | None = None,
) -> Response:
    headers = {"ETag": etag, "Cache-Control": _CACHE_CONTROL}
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    if gzip_body is not None and _serves_gzip(request):
        headers.update({"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
        return Response(
            content=gzip_body(), media_type="application/json", headers=headers
        )
    return Response(content=body(), media_type="application/json", headers=headers)


def _serves_gzip(request: Request) -> bool:
    """圧縮済みの本文を返す要求か(圧縮ミドルウェアが有効で、gzip を受け付ける要求)。"""
    settings = getattr(request.app.state, "settings", None)
    return bool(settings is not None and settings.compress_responses) and accepts_gzip(
        request.scope
    )


# ---------------------------------------------------------------------------
# エンドポイント
# ---------------------------------------------------------------------------
@router.get("/batch")
def get_views_batch(
    request: Request,
    names: str = Query(..., description="カンマ区切りのビュー名"),
    head: str = Query(
        "",
        description=f"names のうち、先頭の {HEAD_ROWS} 行だけを返すビュー名"
        "(カンマ区切り)",
    ),
    service: ViewService = Depends(get_view_service),
    engine: AlertEngine = Depends(get_alert_engine),
    _: None = Depends(require_read_auth),
):
    """複数ビューを 1 リクエストでまとめて返す(ダッシュボード用)。

    存在しないビュー名は黙って無視する。SQL が失敗したビューと、50 秒たっても終わらない
    ビューは ``failed`` に名前を並べ、ほかのビューは返す。共有キャッシュを通すため、同一
    ビューを各カードが個別取得するより DB 負荷が下がる。
    """
    head_names = {name.strip() for name in head.split(",")}
    heads = {
        name: HEAD_ROWS if name in head_names else None
        for name in map(str.strip, names.split(","))
    }
    snaps: dict[str, ViewSnapshot] = {}
    failures: list[str] = []
    for name, result in service.get_snapshots(heads, _BATCH_WAIT).items():
        if isinstance(result, QueryExecutionError):
            failures.append(name)
            continue
        if heads[name] is None:  # 一部の行ではアラートを評価しない
            _evaluate_full(engine, name, result)
        snaps[name] = result
    alerts = dumps(engine.active_alerts())
    failed = dumps(failures)
    keys = [dumps(name) for name in snaps]
    etag = _etag(
        *(key + b"=" + snap.digest.encode() for key, snap in zip(keys, snaps.values())),
        failed,
        alerts,
    )

    def body() -> bytes:
        parts = [
            key + b":" + snap.body(alerts) for key, snap in zip(keys, snaps.values())
        ]
        return b'{"views":{' + b",".join(parts) + b'},"failed":' + failed + b"}"

    return _json_or_304(request, etag, body)


@router.get(
    "/{view_name}",
    response_model=ViewDataResponse,
    responses={304: {"description": "If-None-Match の ETag と一致(本文なし)"}},
)
def get_view(
    view_name: str,
    request: Request,
    limit: int | None = Query(None, ge=1, le=MAX_ROWS, description="返す最大行数"),
    offset: int = Query(
        0, ge=0, le=MAX_ROWS, description="先頭から飛ばす行数(limit 指定時のみ)"
    ),
    service: ViewService = Depends(get_view_service),
    engine: AlertEngine = Depends(get_alert_engine),
    _: None = Depends(require_read_auth),
):
    """ビューを一度だけ取得する(ポーリング用)。"""
    snap = service.get_snapshot(view_name, limit=limit, offset=offset)
    if limit is None:  # ページ(一部の行)ではアラートを評価しない
        _evaluate_full(engine, view_name, snap)
    alerts = dumps(engine.active_alerts())
    etag = _etag(snap.digest.encode(), alerts)
    # 大きなビューは圧縮した本文をスナップショットに残し、要求ごとに圧縮し直さない(#D2-01)。
    # 小さな本文はミドルウェアと同じく圧縮しない(圧縮しても速くならない)。
    gzip_body = (
        (lambda: snap.gzip_body(alerts, GZIP_COMPRESSLEVEL))
        if len(snap.json) >= GZIP_MINIMUM_SIZE
        else None
    )
    return _json_or_304(request, etag, lambda: snap.body(alerts), gzip_body)


def _ascii_filename(stem: str) -> str:
    """``filename=`` 用の ASCII だけのファイル名(拡張子なし)。"""
    ascii_stem = (
        unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
    )
    ascii_stem = _UNSAFE_FILENAME_RE.sub("_", ascii_stem).strip("._")
    return ascii_stem or "export"


def _attachment(stem: str, ext: str) -> str:
    """Content-Disposition。日本語などの名前は RFC 5987 の ``filename*`` で渡す。

    ``filename*`` を解釈しない古いクライアント向けに ASCII の ``filename`` も付ける。
    """
    filename = f"{stem}.{ext}"
    fallback = f"{_ascii_filename(stem)}.{ext}"
    if fallback == filename:
        return f'attachment; filename="{filename}"'
    return (
        f'attachment; filename="{fallback}"; '
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )


@router.get("/{view_name}/export")
def export_view(
    view_name: str,
    format: str = "csv",
    bom: bool = Query(
        False,
        description="CSV の先頭に UTF-8 の BOM を付ける(Excel で開いても文字化けしない)",
    ),
    raw: bool = Query(
        False,
        description=(
            "値をそのまま書き出す。既定では = + - @ などで始まる文字列が表計算ソフトで"
            "数式として実行されないよう、CSV では先頭に ' を付け、xlsx では文字列として書く"
        ),
    ),
    service: ViewService = Depends(get_view_service),
    _: None = Depends(require_read_auth),
):
    """ビューを CSV または Excel(xlsx)でダウンロードする(フェーズ4・H)。

    xlsx は openpyxl が導入されている場合のみ。未導入なら CSV にフォールバックする。
    """
    payload = service.get_view(view_name)
    columns = payload["columns"]
    rows = payload["data"]

    if format == "xlsx":
        try:
            from openpyxl import Workbook
        except ImportError:
            format = "csv"  # openpyxl 未導入なら CSV へ
        else:
            wb = Workbook()
            ws = wb.active

            def append(values: list) -> None:
                ws.append(values)
                # openpyxl は = で始まる文字列を数式として保存する。行の書き込みや API・
                # CSV の取り込みで入った値が Excel で実行されないよう、文字列に戻す(#D6-10)。
                if not raw and any(
                    isinstance(v, str) and v.startswith("=") for v in values
                ):
                    for cell in ws[ws.max_row]:
                        if cell.data_type == "f":
                            cell.data_type = "s"

            append(list(columns))
            for row in rows:
                append([row.get(c) for c in columns])
            buf = io.BytesIO()
            wb.save(buf)
            return Response(
                content=buf.getvalue(),
                media_type=(
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                ),
                headers={"Content-Disposition": _attachment(view_name, "xlsx")},
            )

    buf = io.StringIO()
    if bom:
        buf.write(_BOM)
    writer = csv.writer(buf)

    # = + - @ などで始まる文字列は先頭に ' を付け、Excel などで数式として実行させない
    # (CSV インジェクション対策。#D6-10)。raw=1 なら値をそのまま書く。
    def cell(value: object) -> object:
        return value if raw else neutralize_formula(value)

    writer.writerow([cell(c) for c in columns])
    for row in rows:
        writer.writerow([cell(row.get(c)) for c in columns])
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": _attachment(view_name, "csv")},
    )


# ---------------------------------------------------------------------------
# SSE
# ---------------------------------------------------------------------------
def _sse_thread_limiter() -> anyio.CapacityLimiter:
    """SSE のフレームの計算用のスレッドの枠(イベントループごとに 1 つ)。"""
    try:
        return _sse_limiter.get()
    except LookupError:
        limiter = anyio.CapacityLimiter(SSE_THREADS)
        _sse_limiter.set(limiter)
        return limiter


def _frame(
    snap: ViewSnapshot,
    engine: AlertEngine,
    view_name: str,
    last_key: tuple | None,
) -> tuple | None:
    """スナップショットから SSE 1 フレーム分を作る(:func:`_sse_frame` を参照)。"""
    _evaluate_full(engine, view_name, snap)
    alerts = dumps(engine.active_alerts())
    key = (snap.digest, alerts)
    if key == last_key:
        return None
    return key, snap.text(alerts)


def _sse_frame(
    service: ViewService,
    engine: AlertEngine,
    view_name: str,
    last_key: tuple | None,
) -> tuple | None:
    """SSE 1 フレーム分の (変化の判定キー, data 文字列)。前回から変わらなければ None。

    data 文字列はスナップショットごとに 1 回だけ作り、全クライアントで共有する。
    ほかの購読者が同じビューを計算中なら、スレッドで待たずに
    :class:`ComputationPending` を送出する(呼び出し側が非同期で待つ)。
    """
    if isinstance(service, ViewService):
        snap = service.get_snapshot(view_name, wait=False)
    else:  # 差し替え・テスト用の代役
        snap = service.get_snapshot(view_name)
    return _frame(snap, engine, view_name, last_key)


def _joined_frame(
    pending: ComputationPending,
    service: ViewService,
    engine: AlertEngine,
    view_name: str,
    last_key: tuple | None,
) -> tuple | None:
    """相乗りした計算の結果から SSE 1 フレーム分を作る。

    計算が中断された・待ちの上限を超えたときは、通常どおり取得する。
    """
    try:
        snap = pending.result()
    except LookupError:
        snap = service.get_snapshot(view_name)
    return _frame(snap, engine, view_name, last_key)


async def _next_frame(
    service: ViewService,
    engine: AlertEngine,
    view_name: str,
    last_key: tuple | None,
    server: Server | None = None,
) -> tuple | None:
    """次の SSE フレームをスレッドで作る(SSE 用の枠 ``SSE_THREADS`` の中で)。

    ほかの購読者が同じビューを計算中なら、その終わりをスレッドを使わずに待ってから
    結果を受け取る。大勢が同じ遅いビューを購読していても、待つだけのスレッドで枠が
    埋まらず、計算が終わればすぐ全員に届く。取り消すと、枠だけを返す(SQL は途中で
    止められないので、スレッドは終わるまで動く)。
    """
    limiter = _sse_thread_limiter()

    def unless_stopping(make: Callable[..., tuple | None], *args) -> tuple | None:
        """枠を待つ間に停止が始まっていたら、クエリを始めない。"""
        return None if _stopping(server) else make(*args)

    try:
        return await anyio.to_thread.run_sync(
            unless_stopping,
            _sse_frame,
            service,
            engine,
            view_name,
            last_key,
            limiter=limiter,
            abandon_on_cancel=True,
        )
    except ComputationPending as pending:
        with anyio.move_on_after(_FLIGHT_WAIT):
            while not pending.done.is_set() and not _stopping(server):
                await anyio.sleep(_FLIGHT_POLL)
        return await anyio.to_thread.run_sync(
            unless_stopping,
            _joined_frame,
            pending,
            service,
            engine,
            view_name,
            last_key,
            limiter=limiter,
            abandon_on_cancel=True,
        )


def _known_to_requests(method):
    """uvicorn の ``Server`` のメソッドに、自分をリクエストへ知らせる処理を足す。"""

    @functools.wraps(method)
    async def wrapper(self: Server, *args, **kwargs):
        self.lifespan.state[_server.name] = self  # request.state は、この辞書の写し
        token = _server.set(self)
        try:
            return await method(self, *args, **kwargs)
        finally:
            _server.reset(token)

    return wrapper


# uvicorn は、アプリに Server を渡さない。startup は待ち受けを始めるところなので、その間の
# ContextVar が、どのリクエストにも引き継がれる。on_tick(動いている間、0.1 秒ごと)は、この
# モジュールが import される前から動いている Server のため(ほかのアプリの lifespan の中で、
# monitor-app を読み込むプログラムなど)。そのときは request.state だけに入る。
Server.startup = _known_to_requests(Server.startup)
Server.on_tick = _known_to_requests(Server.on_tick)


def _stopping(server: Server | None) -> bool:
    """uvicorn が接続を受けるのをやめたか。ほかのサーバーで動いているとき(None)は偽。

    uvicorn は配信中の応答が終わるのを待ってから止まる。SSE を自分で終えないと、画面が
    開いている間は止まらない。ASGI の停止の合図(lifespan.shutdown)は接続がすべて閉じた
    後に届くため、使えない。``should_exit`` は、リクエスト数の上限
    (``limit_max_requests``)で止まるときには立たない。
    """
    return server is not None and any(not s.is_serving() for s in server.servers)


async def _sse_event_stream(
    service: ViewService,
    engine: AlertEngine,
    view_name: str,
    interval: float,
    is_disconnected,
    *,
    revision: Callable[[], str] | None = None,
    server: Server | None = None,
):
    """SSE イベントを生成する。データかアラートが変わったときだけ ``message`` を送る。

    ``is_disconnected`` は ``request.is_disconnected``(テストでは差し替え可能)。
    ブロッキングなクエリ/JSON 化はスレッドへ逃がす(:func:`_next_frame`)。
    ``server`` が停止を始めたら、次の確認を待たずに配信を終える。
    ``revision`` は使う設定の版を返す関数。接続したときから変わったら(画面で設定を
    変えた)、``reload`` イベントを送って配信を終える(画面が読み直す)。
    クエリが失敗するか、:data:`_FRAME_WAIT` 秒たっても終わらなければ、``failed`` イベントを
    1 回だけ送り、配信を続ける。切ると、画面が数秒ごとにつなぎ直し、そのたびに ERROR が
    ログに残る。
    """
    last_key: tuple | None = None
    started = revision() if revision is not None else None
    while True:
        if _stopping(server) or await is_disconnected():
            break
        if revision is not None and revision() != started:
            yield {"event": "reload", "data": "settings changed"}
            break
        event = "message"
        try:
            with anyio.move_on_after(_FRAME_WAIT) as wait:
                frame = await _next_frame(service, engine, view_name, last_key, server)
            if wait.cancelled_caught:
                raise no_answer(view_name, _FRAME_WAIT)
        except QueryExecutionError as exc:
            service.log_failure(view_name, exc)
            event, key = "failed", (exc.code,)
            frame = (key, exc.code) if key != last_key else None
        if frame is not None:
            last_key, data = frame
            yield {"event": event, "data": data}
        rest = interval
        while rest >= 0 and not _stopping(server):
            await anyio.sleep(min(rest, _STOP_POLL))
            rest -= _STOP_POLL


class _EventStream(StreamingResponse):
    """Server-Sent Events の応答。``{"event": …, "data": …}`` を順に送る。

    FastAPI の ``EventSourceResponse`` は使わない。送る前のイベントを溜めるので、受け取りの
    遅い画面に古いデータが届き、受け取らなくなった画面(スリープした PC など)の接続が
    切れるたびに、ERROR がログに残る。
    """

    media_type = "text/event-stream"

    async def stream_response(self, send) -> None:
        # サーバーが大きなイベントを分けて送る途中に、ping を挟まない
        turn = anyio.Lock()

        async def write(text: str, more: bool = True) -> None:
            body = {"type": "http.response.body", "body": text.encode()}
            try:
                async with turn:
                    await send({**body, "more_body": more})
            except OSError:  # 画面が閉じた(ASGI 2.4 のサーバー)
                tasks.cancel_scope.cancel()

        async def ping() -> None:
            while True:
                await anyio.sleep(_PING_INTERVAL)
                await write(": ping\r\n\r\n")

        start = {"type": "http.response.start", "status": self.status_code}
        try:
            await send({**start, "headers": self.raw_headers})
        except OSError:  # 要求のすぐ後に、画面が閉じた
            return
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(ping)
            async for e in self.body_iterator:
                # data は 1 行の JSON(文字列の中の改行は、JSON が \n と書く)
                await write(f"event: {e['event']}\r\ndata: {e['data']}\r\n\r\n")
            tasks.cancel_scope.cancel()
        # ping が終わってから送る(これより後に ping を送ると、サーバーがエラーにする)
        await write("", more=False)


@router.get("/{view_name}/stream", response_class=_EventStream)
async def stream_view(
    view_name: str,
    request: Request,
    service: ViewService = Depends(get_view_service),
    engine: AlertEngine = Depends(get_alert_engine),
    config: MonitorConfig = Depends(get_config),
    _: None = Depends(require_read_auth),
):
    """ビューデータを Server-Sent Events で配信する。

    ``refresh_interval_ms`` ごとに確認し、データかアラートが変化したときだけ
    ``message`` イベントを送る。差分がなければ送信しない。共有キャッシュに
    より、複数クライアントが同じビューを購読してもクエリ・JSON 化は 1 回。
    データを取得できない間は ``failed`` イベント(データはエラーコード)を 1 回送る。
    """
    if view_name not in config.views:
        # 配信を始めてからでは 404 を返せない(再接続のたびにエラーになる)ため先に確かめる
        raise ViewNotFoundError(f"ビュー '{view_name}' は定義されていません")
    interval = max(config.refresh_interval_ms, 250) / 1000.0
    services = request.app.state.services
    events = _sse_event_stream(
        service,
        engine,
        view_name,
        interval,
        request.is_disconnected,
        revision=lambda: services.config_revision,
        # state は、受けた Server が必ず入れるが、ミドルウェアが自分の辞書に替えていることがある。
        # ContextVar は、Server を lifespan の中で動かす、別の Server のことがある
        server=getattr(request.state, _server.name, None) or _server.get(),
    )
    return _EventStream(
        events,
        # 届いたデータを、ブラウザやプロキシに保存させない。nginx に溜めさせない
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
