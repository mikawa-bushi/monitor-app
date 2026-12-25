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
        (r'A="say \"hi\"\n\\ \d"', {"A": 'say "hi"\n\\ \\d'}),
        ("A='[\n  1\n]'\nB=2", {"A": "[\n  1\n]", "B": "2"}),
        ("A=it's", {"A": "it's"}),
        # ${名前} は、前の行の値、環境変数の順に探す
        ("A=1\nB=${A}-${FROM_ENV}", {"A": "1", "B": "1-env"}),
        ("FROM_ENV=file\nB='${FROM_ENV}'", {"FROM_ENV": "file", "B": "file"}),
        ("A=${NO}|${NO:-既定}|$A|${A:x}", {"A": "|既定|$A|${A:x}"}),
    ],
)
def test_env_file_notation(monkeypatch, tmp_path, text, expected):
    monkeypatch.setenv("FROM_ENV", "env")
    path = tmp_path / "x.env"
    path.write_bytes(text.encode())
    assert read_env_file(path) == expected


@pytest.mark.parametrize("line", ["A='閉じ忘れ", 'A="1" 余分', "=1"])
def test_a_malformed_line_is_skipped_with_its_line_number(tmp_path, caplog, line):
    path = tmp_path / "x.env"
    path.write_text(f"\nB=2\n{line}\nC=3\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert read_env_file(path) == {"B": "2", "C": "3"}
    (record,) = caplog.records
    assert f"{path} の 3 行目" in record.getMessage()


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
