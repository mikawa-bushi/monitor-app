"""CLI のコマンドを、テストのプロセスの中で実行する。

``CliRunner().invoke(app, ["check"])`` は、終了コード・出力・例外を持つ結果を返す。
出力はファイルへリダイレクトしたときと同じく UTF-8 で受け取り、``output`` には標準出力と
標準エラーを書いた順に混ぜて入れる。
"""

from __future__ import annotations

import io
import os
import sys
from types import SimpleNamespace


class _Capture(io.BytesIO):
    """書かれた内容を、書いた順のまま ``both`` にも写す。"""

    def __init__(self, both: io.BytesIO) -> None:
        super().__init__()
        self.both = both

    def write(self, data) -> int:
        self.both.write(data)
        return super().write(data)


class CliRunner:
    def invoke(self, app, args=(), env=None) -> SimpleNamespace:
        """``app(args)`` を実行する。``env`` の環境変数は、実行の間だけ設定する。

        0 以外で終わったときの ``exception`` は、``SystemExit`` か、コマンドの外まで
        伝わった例外(終了コードは 1)。
        """
        env = env or {}
        both = io.BytesIO()
        out, err = _Capture(both), _Capture(both)
        stdout = io.TextIOWrapper(out, encoding="utf-8", newline="\n")
        stderr = io.TextIOWrapper(
            err, encoding="utf-8", newline="\n", errors="backslashreplace"
        )
        exit_code, exception = 0, None

        saved_streams = sys.stdout, sys.stderr
        saved_env = {key: os.environ.get(key) for key in env}
        sys.stdout, sys.stderr = stdout, stderr
        os.environ.update(env)
        try:
            app(list(args))
        except SystemExit as exc:
            exit_code = exc.code or 0
            exception = exc if exit_code else None
        except Exception as exc:  # noqa: BLE001 - テストが確かめられるよう結果に入れる
            exit_code, exception = 1, exc
        finally:
            sys.stdout, sys.stderr = saved_streams
            for key, value in saved_env.items():
                if value is None:
                    del os.environ[key]
                else:
                    os.environ[key] = value

        stdout.flush()
        stderr.flush()
        result = SimpleNamespace(
            exit_code=exit_code,
            exception=exception,
            output=both.getvalue().decode(),
            stdout=out.getvalue().decode(),
            stderr=err.getvalue().decode(),
        )
        # 閉じておく。ここへ向いたまま残ったログのハンドラを、conftest.py が見分けて外す
        stdout.close()
        stderr.close()
        return result
