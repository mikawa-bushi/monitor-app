"""一覧の API の ``?limit=`` / ``?offset=`` の範囲。

DB に渡せるのは符号付き 64 ビットの整数まで(SQLite の LIMIT・OFFSET と Python の
sqlite3、PostgreSQL の bigint。MySQL は符号なし 64 ビットまで受け付ける)。それより
大きい値は、ほかの読めない値と同じく 422 にする(以前は DB に渡せず 500 だった)。
``/api/audit`` の負の limit は SQLite では「件数の制限なし」になるため、表・ビューと
同じく 1 以上に限る。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from monitor_app import MonitorConfig, TableDef, ViewDef
from monitor_app.main import create_app
from monitor_app.settings.runtime import AppSettings

MAX = 2**63 - 1


@pytest.fixture
def client():
    config = MonitorConfig(
        tables={"t": TableDef(columns={"id": "int", "n": "int"}, primary_key="id")},
        views={"v": ViewDef(query="SELECT id FROM t ORDER BY id")},
    )
    client = TestClient(
        create_app(config, AppSettings(database_url="sqlite://", audit_enabled=True)),
        raise_server_exceptions=False,
    )
    for i in (1, 2, 3):
        assert client.post("/api/tables/t", json={"n": i}).status_code == 201
    return client


@pytest.mark.parametrize("path", ["/api/tables/t", "/api/views/v"])
@pytest.mark.parametrize(
    "query",
    [f"limit={MAX + 1}", f"limit={2**70}", f"limit=1&offset={MAX + 1}"],
)
def test_values_beyond_64_bits_are_refused(client, path, query):
    res = client.get(f"{path}?{query}")
    assert res.status_code == 422, res.text
    assert res.json()["detail"][0]["loc"][0] == "query"


def _ids(client, url: str) -> list[int]:
    return [row["id"] for row in client.get(url).json()["data"]]


@pytest.mark.parametrize("path", ["/api/tables/t", "/api/views/v"])
def test_the_largest_64_bit_values_still_work(client, path):
    assert _ids(client, f"{path}?limit={MAX}") == [1, 2, 3]
    assert _ids(client, f"{path}?limit={MAX}&offset={MAX}") == []
    assert _ids(client, f"{path}?limit=1&offset=1") == [2]


@pytest.mark.parametrize("limit", [MAX + 1, 2**70, -1, 0])
def test_audit_refuses_limits_out_of_range(client, limit):
    res = client.get(f"/api/audit?limit={limit}")
    assert res.status_code == 422, res.text
    assert res.json()["detail"][0]["loc"] == ["query", "limit"]


def test_audit_limits_in_range_work(client):
    newest = client.get("/api/audit?limit=1").json()["entries"]
    assert [e["after"]["id"] for e in newest] == [3]
    assert len(client.get(f"/api/audit?limit={MAX}").json()["entries"]) == 3
    assert len(client.get("/api/audit").json()["entries"]) == 3
