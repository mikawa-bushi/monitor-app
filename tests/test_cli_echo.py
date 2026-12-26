"""コマンドの表示(``echo``): 色は端末にだけ付け、1 行ずつ書いた順に出す。"""

from __future__ import annotations

import ctypes
import io
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
from cli_runner import CliRunner
from contract import helpers

from monitor_app.cli._errors import echo, make_streams_safe


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True

    def fileno(self) -> int:
        return 1


def test_colors_are_written_to_a_terminal(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "stdout", _Terminal())
    echo("赤", color="red")
    echo("見出し", color="yellow", bold=True)
    echo("太字", bold=True)
    echo("そのまま")
    assert sys.stdout.getvalue() == (
        "\x1b[31m赤\x1b[0m\n"
        "\x1b[33m\x1b[1m見出し\x1b[0m\n"
        "\x1b[1m太字\x1b[0m\n"
        "そのまま\n"
    )


def test_each_stream_decides_its_own_colors(tmp_path):
    """標準出力が端末でも、ファイルやパイプへ向けた標準エラーには色のコードを書かない。"""
    pty = pytest.importorskip("pty")
    command = [sys.executable, "-m", "monitor_app", "deploy", "nope"]
    terminal, child = pty.openpty()
    try:
        plain = subprocess.run(
            command,
            cwd=tmp_path,
            env=helpers.child_env(),
            stdout=child,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        colored = subprocess.run(
            command,
            cwd=tmp_path,
            env=helpers.child_env(),
            stdout=subprocess.PIPE,
            stderr=child,
            timeout=60,
        )
        shown = os.read(terminal, 65536).decode("utf-8")
    finally:
        os.close(child)
        os.close(terminal)
    message = "不明な対象です: nope(systemd / windows / all から選んでください)"
    assert (plain.returncode, colored.returncode) == (1, 1)
    assert plain.stderr.decode("utf-8") == f"{message}\n"
    assert shown == f"\x1b[31m{message}\x1b[0m\r\n"


@pytest.mark.parametrize(
    ("accepts", "shown"), [(1, "\x1b[32mOK\x1b[0m\n"), (0, "OK\n")]
)
def test_windows_console_gets_colors_only_when_it_can_show_them(
    monkeypatch, accepts, shown
):
    """色のコードを解釈する設定にできたコンソールにだけ、色を付ける(代役で確かめる)。"""
    requested = []

    def get_mode(console, mode) -> int:
        mode._obj.value = 3
        return 1

    def set_mode(console, mode) -> int:
        requested.append((console.value, mode))
        return accepts

    kernel32 = SimpleNamespace(GetConsoleMode=get_mode, SetConsoleMode=set_mode)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(get_osfhandle=lambda fd: fd + 100)
    )
    monkeypatch.setattr(
        ctypes, "windll", SimpleNamespace(kernel32=kernel32), raising=False
    )
    monkeypatch.setattr(sys, "stdout", _Terminal())
    echo("OK", color="green")
    assert sys.stdout.getvalue() == shown
    assert requested == [(101, 3 | 4)]  # 今の設定に ENABLE_VIRTUAL_TERMINAL_PROCESSING


def test_lines_keep_their_order_across_both_streams():
    def command(args):
        echo("1")
        echo("2", err=True)
        echo("3")

    result = CliRunner().invoke(command)
    assert result.output == "1\n2\n3\n"
    assert (result.stdout, result.stderr) == ("1\n3\n", "2\n")


def test_nothing_happens_without_a_stream(monkeypatch):
    # コンソールの無いプロセス(Windows の pythonw など)では sys.stdout が None になる
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    echo("a", color="red")
    echo("b", err=True)


def test_ascii_streams_are_written_as_utf8():
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="ascii")
    make_streams_safe(stream)
    stream.write("✅ 日本語")
    stream.flush()
    assert buffer.getvalue().decode("utf-8") == "✅ 日本語"
