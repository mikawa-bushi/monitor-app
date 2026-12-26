"""``python -m monitor_app.cli`` で CLI を起動する(単一モジュール時代の起動方法)。

使い方の表示も、従来どおり ``python -m monitor_app.cli`` にする。
"""

from . import app

if __name__ == "__main__":  # pragma: no cover
    app(prog_name="python -m monitor_app.cli")
