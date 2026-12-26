"""画面での設定の編集(管理の機能)。

``GET`` で使う設定と入力欄の候補を返し、``POST /check`` で点検だけ、``PUT`` で点検して
保存し(``PATCH`` は変える項目だけを送る)、``DELETE`` で config.py の設定に戻す。
``POST /alert-preview`` は、保存する前のアラートのルールを今のデータに当てはめる。保存・
リセットはサーバーを止めずに反映する
(:meth:`~monitor_app.container.Services.sync_config`)。開いている画面は、応答の
``X-Monitor-Config`` ヘッダ(SSE では ``reload`` イベント)で設定が変わったことを知り、
読み直す。画面が読み込んだ後にほかの人が保存していれば 409(``STALE_SETTINGS``)。

点検(SQL の空実行)と保存は DB を使うためスレッドで行い、反映はイベントループの上で
行う(アラートの評価を始めるときに asyncio のタスクを作るため)。
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from ...checks import has_errors
from ...exceptions import InvalidPayloadError
from ...services.alert_service import AlertEngine
from ...services.settings_service import EditResult, SettingsEditor
from ...services.view_service import ViewService
from ...settings.declarative import AlertRule, collect_config_warnings
from ...settings.loader import validation_messages
from ...settings.overrides import editable_settings
from ..deps import (
    get_actor,
    get_alert_engine,
    get_settings_editor,
    get_view_service,
    require_admin,
)

router = APIRouter(prefix="/api/settings", tags=["Settings"])


class SettingsBody(BaseModel):
    """画面の設定の内容。"""

    settings: dict[str, Any] = Field(
        description="画面で編集できる項目(GET の settings と同じ形)"
    )
    revision: str | None = Field(
        None,
        description="画面が読み込んだときの版(GET の revision)。今の版と違えば 409",
    )


class SettingsPatchBody(BaseModel):
    """画面の設定のうち、変える項目だけ。"""

    settings: dict[str, Any] = Field(
        description="変える項目だけを書いた JSON Merge Patch(RFC 7386)。"
        "null はその項目を消す。リストは丸ごと置き換わる"
    )
    revision: str = Field(
        description="画面が読み込んだときの版(GET の revision)。今の版と違えば 409"
    )


def _result_body(result: EditResult) -> dict[str, Any]:
    return {
        "ok": not has_errors(result.issues),
        "issues": [
            {
                "level": issue.level,
                "code": issue.code,
                "message": issue.message,
                "hint": issue.hint,
                "blocking": issue in result.blocking,
            }
            for issue in result.issues
        ],
        "view_columns": result.view_columns,
    }


def _page_body(editor: SettingsEditor, result: EditResult | None = None) -> dict:
    """設定ページが読む内容と点検の結果(``result`` が無ければ今の設定を点検する)。"""
    if result is None:
        result = editor.check(editable_settings(editor.config))
    return {**editor.snapshot(), **_result_body(result)}


@router.get("")
async def get_ui_settings(
    editor: SettingsEditor = Depends(get_settings_editor),
    _: None = Depends(require_admin),
):
    """使う設定(config.py + 画面で変えた差分)と、入力欄の候補・今の設定の問題を返す。"""
    return await anyio.to_thread.run_sync(_page_body, editor)


@router.post("/check")
async def check_ui_settings(
    body: SettingsBody,
    editor: SettingsEditor = Depends(get_settings_editor),
    _: None = Depends(require_admin),
):
    """画面の内容を点検する(保存はしない)。``monitor-app check`` と同じ判定。"""
    result = await anyio.to_thread.run_sync(editor.check, body.settings)
    return _result_body(result)


@router.post("/alert-preview")
def preview_alert(
    body: dict[str, Any],
    views: ViewService = Depends(get_view_service),
    engine: AlertEngine = Depends(get_alert_engine),
    _: None = Depends(require_admin),
):
    """アラートのルール 1 つを今のデータに当てはめる(保存も通知もしない)。

    ``rows`` はビューの行数、``matches`` は条件に当てはまる行数、``min``・``max`` は列の
    今の値の範囲、``alert`` は画面に出る形(``/api/alerts`` の 1 件と同じ)。このままでは
    出ることのないルールなら、``problem`` にその理由が入る。
    """
    with collect_config_warnings(display=False):
        try:
            rule = AlertRule.model_validate(body)
        except ValidationError as exc:
            raise InvalidPayloadError("; ".join(validation_messages(exc))) from exc
    return engine.preview(rule, views.get_snapshot(rule.view).payload)


_SAVE_RESPONSES = {
    409: {"description": "画面が読み込んだ後に、ほかの人が保存した"},
    422: {"description": "この保存で増えるエラーが見つかった(保存していない)"},
}


@router.put("", responses=_SAVE_RESPONSES)
async def save_ui_settings(
    request: Request,
    body: SettingsBody,
    editor: SettingsEditor = Depends(get_settings_editor),
    actor: str = Depends(get_actor),
    _: None = Depends(require_admin),
):
    """点検して、この保存で増えるエラーが無ければ保存し、サーバーを止めずに反映する。

    保存するのは config.py との差分だけ。警告と、使っている設定に前からあるエラーは
    保存を止めない(応答の issues に ``blocking: false`` で入る)。
    """
    return await _save(
        request,
        editor,
        partial(editor.save, body.settings, actor, revision=body.revision),
    )


@router.patch("", responses=_SAVE_RESPONSES)
async def patch_ui_settings(
    request: Request,
    body: SettingsPatchBody,
    editor: SettingsEditor = Depends(get_settings_editor),
    actor: str = Depends(get_actor),
    _: None = Depends(require_admin),
):
    """使っている設定のうち、送った項目だけを変えて保存する(点検・反映は PUT と同じ)。"""
    return await _save(
        request,
        editor,
        partial(editor.patch, body.settings, actor, revision=body.revision),
    )


async def _save(
    request: Request, editor: SettingsEditor, save: Callable[[], EditResult]
) -> Any:
    """保存して反映し、設定ページが読む内容を返す(保存しなければ 422 と、その理由)。"""
    result = await anyio.to_thread.run_sync(save)
    if result.config is None:
        return JSONResponse(
            status_code=422,
            content={
                "detail": {
                    "code": "INVALID_SETTINGS",
                    "message": "設定にエラーがあるため保存していません",
                },
                **_result_body(result),
            },
        )
    request.app.state.services.sync_config()
    return await anyio.to_thread.run_sync(_page_body, editor, result)


@router.delete("", responses={409: {"description": "ほかの人が先に保存した"}})
async def reset_ui_settings(
    request: Request,
    revision: str | None = Query(None, description="画面が読み込んだときの版"),
    editor: SettingsEditor = Depends(get_settings_editor),
    actor: str = Depends(get_actor),
    _: None = Depends(require_admin),
):
    """画面で変えた設定をすべて消し、config.py の設定に戻す(サーバーは止めない)。"""
    await anyio.to_thread.run_sync(partial(editor.reset, actor, revision=revision))
    request.app.state.services.sync_config()
    return await anyio.to_thread.run_sync(_page_body, editor)
