"""未知の MONITOR_* 変数への「〜の誤りではありませんか?」の提案が的外れにならないこと。

共通の接頭辞 ``MONITOR_`` まで含めて比べると、MONITOR_URL → MONITOR_PORT や
MONITOR_NAME → MONITOR_API_KEY のように無関係な変数にも提案し、後者は ``check`` で
「認証が有効になりません」のエラー(終了コード 1)になっていた。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from monitor_app.checks import run_checks
from monitor_app.settings import runtime
from monitor_app.settings.declarative import MonitorConfig, TableDef
from monitor_app.settings.runtime import AppSettings, find_unknown_env_keys

SCRIPTS = Path(__file__).parent.parent / "scripts"


@pytest.mark.parametrize(
    ("key", "suggestion"),
    [
        ("MONITOR_DATABSE_URL", "MONITOR_DATABASE_URL"),
        ("MONITOR_API_KYE", "MONITOR_API_KEY"),
        ("MONITOR_APIKEY", "MONITOR_API_KEY"),
        ("MONITOR_LOGLEVEL", "MONITOR_LOG_LEVEL"),
        ("MONITOR_DB_URL", "MONITOR_DATABASE_URL"),
        ("MONITOR_PROTECT_READ", "MONITOR_PROTECT_READS"),
        ("MONITOR_CSVDIR", "MONITOR_CSV_DIR"),
        ("MONITOR_PROT", "MONITOR_PORT"),
        ("MONITOR_ALLOWED_HOST", "MONITOR_ALLOWED_HOSTS"),
    ],
)
def test_real_typos_are_still_suggested(key, suggestion):
    found = find_unknown_env_keys(environ={key: "x"}, env_files=[])
    assert [(f.key, f.suggestion) for f in found] == [(key, suggestion)]


@pytest.mark.parametrize(
    "key",
    [
        "MONITOR_URL",
        "MONITOR_TOKEN",
        "MONITOR_SECRET",
        "MONITOR_ENV",
        "MONITOR_NAME",
        "MONITOR_ALLOWED_EMAIL",  # git フックの変数の綴りの誤り(設定には似ていない)
    ],
)
def test_unrelated_variables_get_no_suggestion(key):
    found = find_unknown_env_keys(environ={key: "x"}, env_files=[])
    assert [(f.key, f.suggestion) for f in found] == [(key, None)]


def test_an_unrelated_variable_is_not_an_authentication_error(monkeypatch, tmp_path):
    monkeypatch.setenv("MONITOR_NAME", "line-3")
    config = MonitorConfig(tables={"t": TableDef(columns=["id"], primary_key="id")})
    issues = [
        issue
        for issue in run_checks(config, AppSettings(_env_file=None))
        if issue.code == "env-unknown-key"
    ]
    assert [issue.level for issue in issues] == ["warning"]
    assert "認証" not in issues[0].message


# ---------------------------------------------------------------------------
# このリポジトリの git フックのスクリプトが読む変数
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not SCRIPTS.is_dir(), reason="scripts/ の無い配布物(sdist)")
def test_variables_read_by_the_repository_scripts_are_not_reported():
    """README のとおりに export した開発者に、check も起動時の警告も何も言わない。"""
    names = {
        name
        for script in SCRIPTS.glob("*.py")
        for name in re.findall(
            r"MONITOR_[A-Z0-9_]+", script.read_text(encoding="utf-8")
        )
    }
    assert {"MONITOR_ALLOWED_EMAILS", "MONITOR_AI_TRACE_EXTRA"} <= names
    environ = dict.fromkeys(names, "x")
    assert find_unknown_env_keys(environ=environ, env_files=[]) == []


def test_a_hook_variable_that_looks_like_a_misspelt_setting_is_still_reported(
    monkeypatch,
):
    hooks = runtime.GIT_HOOK_ENV_KEYS | {"MONITOR_API_KYE"}
    monkeypatch.setattr(runtime, "GIT_HOOK_ENV_KEYS", hooks)
    found = find_unknown_env_keys(environ={"MONITOR_API_KYE": "x"}, env_files=[])
    assert [(f.key, f.suggestion) for f in found] == [
        ("MONITOR_API_KYE", "MONITOR_API_KEY")
    ]
