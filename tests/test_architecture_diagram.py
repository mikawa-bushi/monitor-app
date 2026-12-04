"""docs/architecture.drawio(構成図)が、今のモジュールと合っている。

モジュールを足す・消す・移したら、scripts/draw_architecture.py の表を直して
`uv run python scripts/draw_architecture.py` で図を作り直す。
"""

from __future__ import annotations

import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "draw_architecture.py"

pytestmark = pytest.mark.skipif(
    not SCRIPT.is_file(), reason="scripts/ の無い配布物(sdist)"
)


@pytest.fixture(scope="module")
def drawing():
    spec = importlib.util.spec_from_file_location("draw_architecture", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_diagram_names_every_module_once(drawing):
    package = ROOT / "monitor_app"
    on_disk = sorted(
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if path.name != "__init__.py"
    )
    drawn = [path for *_, modules in drawing.MODULES for path, _ in modules]
    assert sorted(drawn) == on_disk


def test_committed_diagram_is_the_script_output(drawing):
    committed = (ROOT / "docs" / "architecture.drawio").read_text(encoding="utf-8")
    assert committed == drawing.render()


def test_boxes_do_not_overlap_and_edges_connect(drawing):
    for page in ET.fromstring(drawing.render()).iter("diagram"):
        cells = list(page.iter("mxCell"))
        ids = {cell.get("id") for cell in cells}
        top = []
        for cell in cells:
            if cell.get("edge"):
                assert {cell.get("source"), cell.get("target")} <= ids
            elif cell.get("vertex") and cell.get("parent") == "1":
                g = cell.find("mxGeometry")
                top.append([float(g.get(k)) for k in ("x", "y", "width", "height")])
        for i, (x, y, w, h) in enumerate(top):
            for x2, y2, w2, h2 in top[i + 1 :]:
                assert x + w <= x2 or x2 + w2 <= x or y + h <= y2 or y2 + h2 <= y
