"""``.env`` の書き方と、設定の値の優先順位。

書き方の期待値は、2.7.0 まで使っていた python-dotenv の読み方。変わると、パスワードなどが
気付かないうちに別の値になる。
"""

from __future__ import annotations

import logging
import os
import threading

import pytest
from contract import helpers
from pydantic import ConfigDict, Field

from monitor_app.settings.envfile import read_env_file
from monitor_app.settings.runtime import AppSettings


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    helpers.isolate_from_host(monkeypatch, tmp_path)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A=1", {"A": "1"}),
        ("  export A =  1  \n", {"A": "1"}),
        ("# A=1\n\nB=2", {"B": "2"}),
        ("A=1\r\nB=2\r\n", {"A": "1", "B": "2"}),
        ("\ufeffA=1", {"A": "1"}),
        ("A=1\nA=2", {"A": "2"}),
        ("A", {"A": None}),
        ("A=", {"A": ""}),
        # コメントは、前に空白のある # から
        ("A=p#ss # コメント", {"A": "p#ss"}),
        ("A=#1\nB= # なし", {"A": "#1", "B": ""}),
        ("A='p # ss' # コメント", {"A": "p # ss"}),
        # 引用符とエスケープ
        (r"A='it\'s \n'", {"A": r"it's \n"}),
        (r"A='a\\b'", {"A": r"a\b"}),
        (r'A="say \"hi\"\n\\ \d"', {"A": 'say "hi"\n\\ \\d'}),
        ("A='[\n  1\n]'\nB=2", {"A": "[\n  1\n]", "B": "2"}),
        ("A=it's", {"A": "it's"}),
        # Windows のフォルダ(引用符の前の \ は、エスケープではなく値の終わり)
        ("A='D:\\dir\\' # 保存先\nB='x'", {"A": "D:\\dir\\", "B": "x"}),
        (
            "A='D:\\a\\'\nB='D:\\b\\'\nKEY='#1'",  # 閉じる ' を次の行の ' と間違えない
            {"A": "D:\\a\\", "B": "D:\\b\\", "KEY": "#1"},
        ),
        ("A='\\'x\\'\ny'", {"A": "'x'\ny"}),
        # ${名前} は、前の行の値、環境変数の順に探す
        ("A=1\nB=${A}-${FROM_ENV}", {"A": "1", "B": "1-env"}),
        ("FROM_ENV=file\nB='${FROM_ENV}'", {"FROM_ENV": "file", "B": "file"}),
        ("A=${NO}|${NO:-既定}|$A|${A:x}", {"A": "|既定|$A|${A:x}"}),
        ("A=\nB=${A:-既定}", {"A": "", "B": ""}),
    ],
)
def test_env_file_notation(monkeypatch, tmp_path, text, expected):
    monkeypatch.setenv("FROM_ENV", "env")
    path = tmp_path / "x.env"
    path.write_bytes(text.encode())
    assert read_env_file(path) == expected


@pytest.mark.parametrize("line", ["A='閉じ忘れ", 'A="1" 余分', 'A="D:\\"', "=1"])
def test_a_malformed_line_is_skipped_with_its_line_number(tmp_path, caplog, line):
    path = tmp_path / "x.env"
    path.write_text(f"\nB=2\n{line}\nC=3\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert read_env_file(path) == {"B": "2", "C": "3"}
    (record,) = caplog.records
    assert f"{path} の 3 行目" in record.getMessage()


def test_a_missing_quote_is_reported_where_the_value_starts(tmp_path, caplog):
    """閉じ引用符を探して次の行まで読んでも、案内するのは値を書き始めた行。"""
    path = tmp_path / "x.env"
    path.write_text('A="閉じ忘れ\nB="2"\nC=3\n', encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert read_env_file(path) == {"C": "3"}
    assert "1 行目" in caplog.text


def test_arguments_beat_the_environment_which_beats_env_files(monkeypatch, tmp_path):
    (tmp_path / "first.env").write_text(
        "MONITOR_PORT=1\nMONITOR_HOST=first\nMONITOR_SMTP_PORT=1\nMONITOR_ROOT_PATH=/a\n"
    )
    (tmp_path / "second.env").write_text(
        "monitor_port=2\nmonitor_host=second\nMONITOR_SMTP_PORT=2\n"
    )
    monkeypatch.setenv("Monitor_Port", "3")
    monkeypatch.setenv("MONITOR_HOST", "environ")
    settings = AppSettings(_env_file=("first.env", "second.env", "無い.env"), port=4)
    assert (settings.port, settings.host) == (4, "environ")
    assert (settings.smtp_port, settings.root_path) == (2, "/a")
    assert settings.smtp_host is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="名前付きパイプの無い OS")
def test_a_named_pipe_is_read_as_an_env_file(tmp_path):
    pipe = tmp_path / ".env"
    os.mkfifo(pipe)
    text = "MONITOR_PORT=1234\n"
    writer = threading.Thread(target=pipe.write_text, args=(text,), daemon=True)
    writer.start()
    assert AppSettings().port == 1234
    writer.join()


def test_cors_origins_are_read_as_json(monkeypatch):
    monkeypatch.setenv("MONITOR_CORS_ORIGINS", '["http://a", "http://b"]')
    assert AppSettings().cors_origins == ["http://a", "http://b"]
    monkeypatch.setenv("MONITOR_CORS_ORIGINS", "null")
    assert AppSettings().cors_origins == []


def test_the_env_file_may_be_in_the_home_folder(monkeypatch, tmp_path):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    (tmp_path / "x.env").write_text("MONITOR_PORT=1234\n")
    assert AppSettings(_env_file="~/x.env").port == 1234


def test_options_of_pydantic_settings_are_refused():
    """黙って無視すると、``_secrets_dir`` から読むはずの API キーが無いまま動く。"""
    with pytest.raises(TypeError, match="_secrets_dir"):
        AppSettings(_secrets_dir="/run/secrets")


@pytest.mark.parametrize("option", ["env_file", "env_prefix", "secrets_dir"])
def test_an_option_of_pydantic_settings_in_the_model_config_is_an_error(
    option, monkeypatch
):
    """これも、黙って無視すると API キーが無いまま動く。"""

    class Settings(AppSettings):
        model_config = ConfigDict(**{option: "x"})

    with pytest.raises(TypeError, match=option):
        Settings()
    assert AppSettings().api_key is None  # 継承元は変わらない
    monkeypatch.setitem(AppSettings.model_config, option, "x")
    with pytest.raises(TypeError, match=option):
        AppSettings()


class _Vault(AppSettings):
    """API キーを、自分の保管場所から読む。"""

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, *others):
        return init_settings, lambda: {"api_key": "from-vault"}, *others


class _Renamed(AppSettings):
    api_key: str | None = Field(None, validation_alias="COMPANY_API_KEY")


class _AllRenamed(AppSettings):
    model_config = ConfigDict(alias_generator="COMPANY_{}".format)


class _Strict(AppSettings):
    """.env の MONITOR_API_KYE のような誤りで、起動を止めるつもりのクラス。"""

    model_config = ConfigDict(extra="forbid")


class _Open(AppSettings):
    """.env に足した MONITOR_ の値を、項目を書かずに読むつもりのクラス。"""

    model_config = ConfigDict(extra="allow")


@pytest.mark.parametrize(
    ("settings", "word"),
    [
        (_Vault, "settings_customise_sources"),
        (_Renamed, "alias"),
        (_AllRenamed, "alias"),
        (_Strict, "extra"),
        (_Open, "extra"),
    ],
)
def test_a_subclass_that_would_lose_its_api_key_is_an_error(
    settings, word, monkeypatch
):
    monkeypatch.setenv("COMPANY_API_KEY", "secret")
    with pytest.raises(TypeError, match=word):
        settings()


def test_a_subclass_keeps_the_options_of_pydantic():
    class Settings(AppSettings):
        model_config = ConfigDict(frozen=True, extra="ignore")
        line: str = "A"
        started: threading.Event | None = None

    assert Settings(line="B").line == "B"


def test_defaults_of_a_subclass_are_checked():
    class Settings(AppSettings):
        api_key: str | None = " "
        root_path: str = "monitor/"

    settings = Settings()
    assert (settings.api_key, settings.root_path) == (None, "/monitor")
