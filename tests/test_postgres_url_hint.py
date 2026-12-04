"""``postgres://`` の接続 URL の案内が、インストール済みのドライバで動く書き方を示すこと。

psycopg は追加のインストール(monitor-app[postgres])が要る。入っていないのに
``postgresql+psycopg://`` を勧めると、書き換えた後に「ドライバ psycopg が
インストールされていません」でもう一度止まる。

``monitor-app check`` も、ほかのコマンドが止まる接続 URL を同じ文と案内のエラーにする
(以前は「表定義を読めない」という警告だけで OK、終了コード 0 だった)。
"""

from __future__ import annotations

import importlib.util
import sys

import pytest
from contract import helpers
from sqlalchemy.exc import NoSuchModuleError
from typer.testing import CliRunner

from monitor_app.cli import app
from monitor_app.cli._errors import explain_error

#: パスワード(どの出力にも出てはいけない文字列)。
SECRET = "s3cret-pw"
#: ほかのコマンドがエンジンを作るときに止まる接続 URL。
REFUSED_URLS = {
    # Heroku などの接続文字列(SQLAlchemy の名前は postgresql)
    "postgres-scheme": f"postgres://monitor:{SECRET}@127.0.0.1:5432/monitor",
    # ドライバ名の綴りの誤り(DB のファイルがまだ無くても止まる)
    "driver-typo": "sqlite+pysqllite:///instances/database.db",
    # 同梱していない mysqlclient(MySQLdb)を使う
    "missing-driver": f"mysql://monitor:{SECRET}@127.0.0.1:3306/monitor",
    # パスワードの @ をエンコードしていない
    "unencoded-at": f"postgresql+pg8000://monitor:Top@{SECRET}@127.0.0.1/monitor",
}


def _hint() -> str:
    explained = explain_error(
        NoSuchModuleError("Can't load plugin: sqlalchemy.dialects:postgres")
    )
    assert explained is not None
    return explained[1] or ""


def test_without_psycopg_the_bundled_pg8000_is_suggested(monkeypatch):
    real = importlib.util.find_spec

    def find_spec(name, *args, **kwargs):
        return None if name == "psycopg" else real(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    hint = _hint()
    assert "postgresql+pg8000://(同梱のドライバ)に書き換えます" in hint
    assert 'pip install "monitor-app[postgres]"' in hint


def test_with_psycopg_it_is_suggested(monkeypatch):
    real = importlib.util.find_spec

    def find_spec(name, *args, **kwargs):
        if name == "psycopg":
            return object()
        return real(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", find_spec)
    assert "postgresql+psycopg:// に書き換えます" in _hint()


@pytest.fixture
def project(tmp_path, monkeypatch) -> None:
    helpers.isolate_from_host(monkeypatch, tmp_path)
    monkeypatch.chdir(helpers.start_project(tmp_path))
    # mysqlclient が入っている PC でも、同梱していない環境と同じにする
    monkeypatch.setitem(sys.modules, "MySQLdb", None)


@pytest.mark.parametrize("url", REFUSED_URLS.values(), ids=REFUSED_URLS.keys())
def test_check_refuses_what_the_other_commands_refuse_with_the_same_hint(
    project, monkeypatch, url
):
    monkeypatch.setenv("MONITOR_DATABASE_URL", url)
    runner = CliRunner()
    refused = runner.invoke(app, ["import-csv"])
    assert refused.exit_code == 1
    message, hint = refused.stderr.splitlines()[:2]
    assert hint.startswith("ヒント: ")

    checked = runner.invoke(app, ["check"])
    assert checked.exit_code == 1
    lines = checked.stdout.splitlines()
    assert f"  - {message}" in lines
    assert f"    {hint}" in lines
    assert "表定義を読めない" not in checked.output  # 同じ誤りは 1 回だけ知らせる
    assert SECRET not in refused.output + checked.output


#: DB を使うコマンド(import-csv と同じエラーと終了コードで止まること)。
DB_COMMANDS = {
    "migrate": ["migrate"],
    "migrate-dry-run": ["migrate", "--dry-run"],
    "import-csv-if-empty": ["import-csv", "--if-empty"],
    "sync-sources": ["sync-sources"],
    "backup": ["backup"],
    "restore": ["restore", "backup.db", "--yes"],
}


@pytest.mark.parametrize("command", DB_COMMANDS.values(), ids=DB_COMMANDS.keys())
@pytest.mark.parametrize("url", REFUSED_URLS.values(), ids=REFUSED_URLS.keys())
def test_every_database_command_refuses_the_url_like_import_csv(
    project, monkeypatch, url, command
):
    monkeypatch.setenv("MONITOR_DATABASE_URL", url)
    runner = CliRunner()
    expected = runner.invoke(app, ["import-csv"])
    result = runner.invoke(app, command)
    assert (result.exit_code, result.stderr) == (1, expected.stderr)
    assert SECRET not in result.output
