"""コマンドラインの引数: オプションを書ける場所・誤りの知らせ方・ヘルプの折り返し。"""

from __future__ import annotations

import os
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest
from cli_runner import CliRunner
from contract import helpers

from monitor_app.cli import COMMANDS, app
from monitor_app.cli._args import expand_args, new_parser


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    helpers.isolate_from_host(monkeypatch, tmp_path)


def _run(*args: str):
    return CliRunner().invoke(app, args, env={"COLUMNS": "80"})


# ---------------------------------------------------------------------------
# 引数の読み取り
# ---------------------------------------------------------------------------
def test_options_may_stand_between_positional_arguments(tmp_path):
    assert _run("startproject", "proj").exit_code == 0
    result = _run("deploy", "systemd", "--project", "proj", "windows")
    assert result.exit_code == 0, result.output
    names = {path.name for path in (tmp_path / "proj").iterdir()}
    assert {"monitor-app.service", "start-monitor.bat"} <= names


def test_a_name_after_two_hyphens_may_start_with_a_hyphen(tmp_path):
    result = _run("startproject", "--", "-p")
    assert result.exit_code == 0, result.output
    assert (tmp_path / "-p" / "config.py").is_file()


def test_two_hyphens_may_stand_before_the_command(tmp_path):
    result = _run("--", "startproject", "proj")
    assert result.exit_code == 0, result.output
    assert (tmp_path / "proj" / "config.py").is_file()


@pytest.mark.parametrize(
    ("args", "prog", "message"),
    [
        ([], "monitor-app", "コマンドを指定してください"),
        (["zzz"], "monitor-app", "'zzz' というコマンドはありません"),
        (
            ["chek"],
            "monitor-app",
            "'chek' というコマンドはありません(check の誤りではありませんか?)",
        ),
        (  # オプション名は省略できない
            ["check", "--conf", "x"],
            "monitor-app check",
            "--conf というオプションはありません(--config の誤りではありませんか?)",
        ),
        (["check", "--config"], "monitor-app check", "--config の値がありません"),
    ],
)
def test_usage_errors_name_the_mistake_and_the_command(args, prog, message):
    result = _run(*args)
    assert (result.exit_code, result.stdout) == (2, "")
    assert result.stderr.startswith(f"usage: {prog} [-h] ")
    assert result.stderr.endswith(f"\n{prog}: error: {message}\n")


def test_expand_args_works_like_a_unix_shell(tmp_path, monkeypatch):
    for name in ("a.csv", "b.csv"):
        (tmp_path / name).touch()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("CSV_FILE", "a.csv")
    assert sorted(expand_args(["*.csv"])) == ["a.csv", "b.csv"]
    assert [Path(arg) for arg in expand_args(["~/b.csv"])] == [tmp_path / "b.csv"]
    # 一致するファイルの無い引数は、書いたまま渡す
    assert expand_args(["serve", "$CSV_FILE", "*.txt"]) == ["serve", "a.csv", "*.txt"]


def test_windows_command_line_is_expanded(tmp_path, monkeypatch):
    (tmp_path / "proj").mkdir()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["monitor-app", "startproject", "pr*"])
    result = CliRunner().invoke(lambda _args: app())
    assert result.exit_code == 1
    assert "proj' は既に存在します" in result.stderr


# ---------------------------------------------------------------------------
# 出力先
# ---------------------------------------------------------------------------
def _run_child(args: list[str], cwd: Path, stdout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "monitor_app", *args],
        cwd=cwd,
        env=helpers.child_env(TERM="xterm"),
        stdout=stdout,
        stderr=subprocess.PIPE,
        timeout=60,
    )


@pytest.mark.skipif(os.name == "nt", reason="Windows では別の種類のエラーになる")
@pytest.mark.parametrize("args", [["--help"], ["startproject", "proj"]])
def test_a_closed_pipe_ends_the_command_quietly(tmp_path, args):
    """読む側が先に終わったとき(``| head`` など)は、何も言わずに終了コード 1 で終える。"""
    reader, writer = os.pipe()
    os.close(reader)
    try:
        done = _run_child(args, tmp_path, stdout=writer)
    finally:
        os.close(writer)
    assert (done.returncode, done.stderr) == (1, b"")


@pytest.mark.skipif(os.name == "nt", reason="sh が無い")
def test_a_command_works_without_a_standard_output(tmp_path):
    done = subprocess.run(
        f'"{sys.executable}" -m monitor_app startproject proj >&-',
        shell=True,
        cwd=tmp_path,
        env=helpers.child_env(),
        stderr=subprocess.PIPE,
        timeout=60,
    )
    assert (done.returncode, done.stderr) == (0, b"")
    assert (tmp_path / "proj" / "config.py").is_file()


def test_redirected_usage_errors_have_no_colors(tmp_path):
    """標準出力だけが端末のとき、ファイルやパイプへ向けた誤りの説明に色を付けない。"""
    pty = pytest.importorskip("pty")
    terminal, child = pty.openpty()
    try:
        done = _run_child(["chek"], tmp_path, stdout=child)
    finally:
        os.close(child)
        os.close(terminal)
    assert done.returncode == 2
    assert done.stderr.startswith(b"usage: monitor-app [-h] ")
    assert b"\x1b" not in done.stderr


# ---------------------------------------------------------------------------
# ヘルプの折り返し
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("args", [[], *([name] for name in COMMANDS)])
def test_help_fits_in_80_columns(args):
    result = _run(*args, "-h")
    assert result.exit_code == 0, result.output
    for line in result.stdout.splitlines():
        wide = sum(unicodedata.east_asian_width(ch) in "FW" for ch in line)
        assert len(line) + wide <= 80, line


def test_help_wraps_without_breaking_words_or_joining_paragraphs(monkeypatch):
    monkeypatch.setenv("COLUMNS", "30")
    description = """全角の文字は 2 桁と数える。

    改行した日本語は
    つなげて、英数字の語(--import-csv-if-empty など)は切らない。
    """
    shown = new_parser("x", description).format_help()
    assert shown.startswith(
        "usage: x [-h]\n"
        "\n"
        "全角の文字は 2 桁と数える。\n"
        "\n"
        "改行した日本語はつなげて、英\n"
        "数字の語\n"
        "(--import-csv-if-empty など)\n"
        "は切らない。\n"
        "\n"
    ), shown
