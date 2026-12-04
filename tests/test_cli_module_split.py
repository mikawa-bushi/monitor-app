"""cli のモジュールを _common.py・_errors.py(エラーの表示)・_signals.py(停止の
シグナル)に分けても、アプリがコマンド群を使い、``--help`` の起動が軽いままであること。"""

from __future__ import annotations

import subprocess
import sys

from monitor_app.cli import _errors


def test_the_app_still_uses_the_monitor_group():
    from monitor_app.cli import app

    assert app.info.cls is _errors.MonitorGroup


def test_help_does_not_import_sqlalchemy():
    # エラー表示を分けても、--help で重いモジュールを読み込まない(起動を軽く保つ)
    code = (
        "import sys\n"
        "from monitor_app.cli import app\n"
        "print('sqlalchemy' in sys.modules)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"
