"""接続 URL の誤りの案内が、URL の書き方と、ドライバを入れるコマンドの両方を示すこと。

PostgreSQL と MySQL のドライバは追加機能(monitor-app[postgres] など)で入れる。URL の
書き方だけを勧めると、書き換えた後に「ドライバ psycopg がインストールされていません」で
もう一度止まる。

``monitor-app check`` も、ほかのコマンドが止まる接続 URL を同じ文と案内のエラーにする
(以前は「表定義を読めない」という警告だけで OK、終了コード 0 だった)。
"""

from __future__ import annotations

import sys

import pytest
from cli_runner import CliRunner
from contract import helpers
from sqlalchemy.exc import NoSuchModuleError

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
    # 追加機能に無い mysqlclient(MySQLdb)を使う
    "missing-driver": f"mysql://monitor:{SECRET}@127.0.0.1:3306/monitor",
    # 追加機能(monitor-app[mysql])を入れていない
    "missing-extra": f"mysql+pymysql://monitor:{SECRET}@127.0.0.1:3306/monitor",
    # パスワードの @ をエンコードしていない
    "unencoded-at": f"postgresql+pg8000://monitor:Top@{SECRET}@127.0.0.1/monitor",
}


def _hint(exc: Exception) -> str:
    explained = explain_error(exc)
    assert explained is not None
    return explained[1] or ""


def test_a_postgres_url_is_answered_with_the_new_url_and_the_extra():
    hint = _hint(NoSuchModuleError("Can't load plugin: sqlalchemy.dialects:postgres"))
    assert "postgresql+psycopg:// に書き換えます" in hint
    assert 'pip install "monitor-app[postgres]"' in hint
    assert '"monitor-app[pg8000]"' in hint  # psycopg を入れられない 32 ビットの ARM


@pytest.mark.parametrize(
    ("module", "extra"),
    [("psycopg", "postgres"), ("pymysql", "mysql"), ("pg8000", "pg8000")],
)
def test_a_missing_driver_is_answered_with_its_extra(module, extra):
    hint = _hint(ModuleNotFoundError(f"No module named '{module}'", name=module))
    for command in ("pip install", "pipx install --force", "uv tool install"):
        assert f'{command} "monitor-app[{extra}]"' in hint
    # pipx と uv は、書いた追加機能だけに入れ替える
    assert f'"monitor-app[xlsx,{extra}]"' in hint


@pytest.fixture
def project(tmp_path, monkeypatch) -> None:
    helpers.isolate_from_host(monkeypatch, tmp_path)
    monkeypatch.chdir(helpers.start_project(tmp_path))
    # MySQL のドライバが入っている PC でも、入っていない環境と同じにする
    monkeypatch.setitem(sys.modules, "MySQLdb", None)
    monkeypatch.setitem(sys.modules, "pymysql", None)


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
