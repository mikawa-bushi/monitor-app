"""README(日本語・英語)と API ドキュメントに書いた名前が、動くアプリと合っている。

設定・コマンド・URL・config.py のキーを足したら、README にも書く。アプリだけを変えて
README が古くなること、README にアプリに無い名前が残ることを、ここで止める。
文章の中身(その設定が何をするか)までは確かめない。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pydantic
import pytest
from contract import snapshot

from monitor_app.api.routers import pages
from monitor_app.settings import declarative
from monitor_app.settings.runtime import AppSettings, known_env_keys

ROOT = Path(__file__).resolve().parent.parent
READMES = ("README_ja.md", "README.md")
#: このリポジトリのコミット前の点検(scripts/check_*.py)が読む変数。アプリの設定ではない。
HOOK_VARIABLES = {"MONITOR_ALLOWED_EMAILS", "MONITOR_AI_TRACE_EXTRA"}
#: テストだけが読む変数(CONTRIBUTING.md に書いてある)の接頭辞。
TEST_PREFIX = "MONITOR_TEST"
ENV_NAME = re.compile(r"MONITOR_[A-Z0-9_]*[A-Z0-9]")
#: 設定の表の行。既定値の欄は `値` か、未設定を表す (未設定) / (unset)。
SETTING_ROW = re.compile(
    r"^\| `(MONITOR_[A-Z0-9_]+)` \| (`[^`|]*`|\((?:未設定|unset)\)) \|", re.MULTILINE
)
#: コードのコメントに書く内部 ID。利用者が読む文には書かない(CONTRIBUTING.md)。
INTERNAL_ID = re.compile(
    r"\(#[A-Z]?\d+\)|\b(?:PERF|DX|CRIT|ARCH|DEPLOY|FE)-\d+\b|\bD[1-8]-\d+\b"
)
BUNDLE_CONFIG = ROOT / "tools" / "precommit-bundle" / "pre-commit-config.yaml"


def _readme(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _settings() -> dict[str, Any]:
    """環境変数名 → 既定値。"""
    found = {}
    for name, field in AppSettings.model_fields.items():
        default = (
            field.default if field.default_factory is None else field.default_factory()
        )
        found[f"MONITOR_{name.upper()}"] = default
    return found


def _as_shown(default: Any) -> str | None:
    """既定値を README の表の書き方にする(未設定は None)。"""
    if default is None:
        return None
    if isinstance(default, bool):
        return str(default).lower()
    if isinstance(default, float) and default.is_integer():
        return str(int(default))
    if isinstance(default, (list, str)) and not default:
        return json.dumps(default)
    return str(default)


def _commands() -> dict[str, set[str]]:
    """コマンド名 → 長いオプション(共通のオプションは "monitor-app" の下)。"""
    contract = snapshot.cli_contract()
    params = {name: command["params"] for name, command in contract["commands"].items()}
    params["monitor-app"] = contract["group_params"]
    return {
        name: {
            opt
            for param in params[name]
            for opt in param["opts"]
            if opt.startswith("--")
        }
        for name in params
    }


def _config_keys() -> dict[str, set[str]]:
    """config.py のクラス名 → キー(入出力で別名を使うキーは別名)。"""
    return {
        name: {field.alias or key for key, field in model.model_fields.items()}
        for name, model in vars(declarative).items()
        if isinstance(model, type)
        and issubclass(model, pydantic.BaseModel)
        and model.__module__ == declarative.__name__
        and not name.startswith("_")
    }


@pytest.mark.parametrize("name", READMES)
def test_readme_names_every_setting(name):
    missing = set(_settings()) - set(ENV_NAME.findall(_readme(name)))
    assert sorted(missing) == []


@pytest.mark.parametrize("name", READMES)
def test_readme_names_only_real_settings(name):
    named = {
        env
        for env in ENV_NAME.findall(_readme(name))
        if not env.startswith(TEST_PREFIX)
    }
    assert sorted(named - known_env_keys() - HOOK_VARIABLES) == []


@pytest.mark.parametrize("name", READMES)
def test_readme_shows_the_real_defaults(name):
    settings = _settings()
    rows = SETTING_ROW.findall(_readme(name))
    assert {env for env, _ in rows} == set(settings)
    wrong = {
        env: shown
        for env, shown in rows
        if (shown.strip("`") if shown.startswith("`") else None)
        != _as_shown(settings[env])
    }
    assert wrong == {}


@pytest.mark.parametrize("name", READMES)
def test_readme_names_every_command_and_option(name):
    text = _readme(name)
    missing = []
    for command, options in _commands().items():
        if command != "monitor-app" and f"monitor-app {command}" not in text:
            missing.append(command)
        missing += [f"{command} {opt}" for opt in sorted(options) if opt not in text]
    assert missing == []


@pytest.mark.parametrize("name", READMES)
def test_readme_lists_every_url(name, app):
    text = _readme(name)
    paths = [*app.openapi()["paths"], *(route.path for route in pages.router.routes)]
    # /api/tables/{table_name}/{record_id} は、README では {table}・{id} と書く。
    # 名前の違いに左右されないよう、最初の { の手前までを探す
    fixed_parts = {path.split("{")[0].rstrip("/") for path in paths} - {""}
    assert sorted(part for part in fixed_parts if part not in text) == []


@pytest.mark.parametrize("name", READMES)
def test_readme_names_every_config_key(name):
    text = _readme(name)
    missing = {
        model: sorted(key for key in keys if f"`{key}`" not in text)
        for model, keys in _config_keys().items()
    }
    assert {model: keys for model, keys in missing.items() if keys} == {}


def test_api_docs_show_no_internal_id(app):
    found = INTERNAL_ID.findall(json.dumps(app.openapi(), ensure_ascii=False))
    assert sorted(set(found)) == []


@pytest.mark.skipif(not BUNDLE_CONFIG.is_file(), reason="tools/ の無い配布物(sdist)")
def test_precommit_bundle_pins_the_same_formatter_versions():
    """ほかのリポジトリに配る一式が、このリポジトリと同じ版の black・ruff を使う。"""

    def revs(path: Path) -> dict[str, str]:
        pairs = re.findall(
            r"- repo: (\S+)\n\s+rev: (\S+)", path.read_text(encoding="utf-8")
        )
        return {repo: rev for repo, rev in pairs if "black" in repo or "ruff" in repo}

    assert revs(BUNDLE_CONFIG) == revs(ROOT / ".pre-commit-config.yaml") != {}
