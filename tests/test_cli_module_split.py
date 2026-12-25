"""cli を役割ごとのモジュールに分けても、``--help`` の起動が軽いままであること。"""

from __future__ import annotations

import subprocess
import sys


def test_help_does_not_import_heavy_modules():
    code = (
        "import sys\n"
        "from monitor_app.cli import app\n"
        "try:\n"
        "    app(['check', '--help'])\n"
        "except SystemExit:\n"
        "    pass\n"
        "print({'fastapi', 'sqlalchemy', 'uvicorn'} & set(sys.modules), file=sys.stderr)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stderr.strip() == "set()"
