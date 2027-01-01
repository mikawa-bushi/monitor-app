"""AI エージェントの ``read_data`` が、実サーバーでも SQLite と同じに答える。

実行方法は conftest.py を参照(``MONITOR_TEST_PG_URL`` / ``MONITOR_TEST_MYSQL_URL``)。
"""

from __future__ import annotations

import json

import pytest
from data_query_cases import CASES, CONFIG, ROWS
from fastapi.testclient import TestClient

from monitor_app.main import create_app
from monitor_app.services.agent_tools import TOOLS, ReadDataArguments
from monitor_app.services.view_service import dumps
from monitor_app.settings.runtime import AppSettings

pytestmark = pytest.mark.server_db


def test_questions_have_the_same_answers(server_url):
    app = create_app(CONFIG, AppSettings(_env_file=None, database_url=server_url))
    with TestClient(app) as client:
        assert client.post("/api/ingest/m", json=ROWS).status_code == 200
        wrong = {}
        for name, query, rows, total in CASES:
            for kind, source in (("table", "m"), ("view", "m_view")):
                args = ReadDataArguments(kind=kind, name=source, **query)
                try:
                    answer = TOOLS["read_data"].run(app.state.services, args)
                    answer = json.loads(dumps(answer))
                    got = (
                        [list(row.values()) for row in answer["rows"]],
                        answer["total"],
                    )
                except Exception as exc:  # noqa: BLE001
                    got = repr(exc), repr(exc.__cause__)
                if got != (rows, total):
                    wrong[name, kind] = got
        assert wrong == {}
