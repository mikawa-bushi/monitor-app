"""``read_data`` の絞り込み・並べ替え・集計(表とビュー)。"""

from __future__ import annotations

import json
import sqlite3
import threading
from decimal import Decimal
from types import SimpleNamespace

import pytest
from data_query_cases import CASES, CONFIG, ROWS
from fastapi.testclient import TestClient
from pydantic import ValidationError

from monitor_app import MonitorConfig, TableDef, ViewDef
from monitor_app.exceptions import MonitorAppError
from monitor_app.main import create_app
from monitor_app.services import agent_tools, data_query
from monitor_app.services.agent_tools import TOOLS, ReadDataArguments, ToolError
from monitor_app.services.view_service import dumps
from monitor_app.settings.runtime import AppSettings

SOURCES = {"table": "m", "view": "m_view"}


def _app(config) -> TestClient:
    return TestClient(
        create_app(config, AppSettings(_env_file=None, database_url="sqlite://"))
    )


@pytest.fixture(scope="module")
def client():
    client = _app(CONFIG)
    assert client.post("/api/ingest/m", json=ROWS).status_code == 200
    return client


def _read(client, **arguments) -> SimpleNamespace:
    args = ReadDataArguments(**arguments)
    answer = json.loads(dumps(TOOLS["read_data"].run(client.app.state.services, args)))
    return SimpleNamespace(
        rows=[list(row.values()) for row in answer["rows"]],
        total=answer["total"],
        notes=answer.get("notes", []),
    )


@pytest.mark.parametrize("kind", SOURCES)
@pytest.mark.parametrize(
    ("query", "rows", "total"), [case[1:] for case in CASES], ids=[c[0] for c in CASES]
)
def test_answers(client, kind, query, rows, total):
    answer = _read(client, kind=kind, name=SOURCES[kind], **query)
    assert (answer.rows, answer.total) == (rows, total)


@pytest.mark.parametrize("kind", SOURCES)
@pytest.mark.parametrize(
    ("query", "named"),
    [
        ({"columns": ["id; DROP TABLE m"]}, "使える列: id、at"),
        ({"order_by": "nope"}, "order_by"),
        ({"aggregates": [{"fn": "sum", "column": "機械"}]}, "数値ではない"),
        ({"aggregates": [{"fn": "sum"}]}, "column"),
        ({"columns": ["id"], "aggregates": [{"fn": "count"}]}, "columns に書いた列"),
        ({"group_by": [{"column": "id", "period": "day"}]}, "period"),
        ({"where": [{"column": "temp", "op": ">", "value": "熱い"}]}, "熱い"),
        ({"where": [{"column": "at", "op": ">", "value": "昨日"}]}, "昨日"),
        ({"where": [{"column": "at", "op": ">", "value": ""}]}, "null"),
        ({"where": [{"column": "temp", "op": ">", "value": None}]}, "null"),
        ({"where": [{"column": "temp", "op": "=="}]}, "value か other_column"),
        ({"where": [{"column": "id", "op": "in", "value": 1}]}, "リスト"),
        ({"where": [{"column": "id", "op": "==", "value": [1]}]}, "in"),
        ({"where": [{"column": "機械", "op": "contains", "value": ""}]}, "1 文字"),
        ({"where": [{"column": "機械", "op": "==", "value": "a\0"}]}, "NUL"),
        ({"where": [{"column": "day", "op": "<", "other_column": "at"}]}, "種類"),
        (
            {"where": [{"column": "機械", "op": "contains", "other_column": "機械"}]},
            "other_column",
        ),
    ],
)
def test_mistakes_are_explained(client, kind, query, named):
    with pytest.raises(ToolError, match=named):
        _read(client, kind=kind, name=SOURCES[kind], **query)


def test_view_columns_may_have_any_name():
    sql = """
        SELECT 1 AS "COUNT(*)", '2026-12-10' AS "a""b", 20261210 AS "温度[%]", 'x' AS n
        UNION ALL SELECT 2, '2026/12/9 8:00', 20261209, NULL
    """
    client = _app(MonitorConfig(views={"v": ViewDef(query=sql)}))

    def ids(**query):
        found = _read(client, kind="view", name="v", columns=["COUNT(*)"], **query)
        return [row[0] for row in found.rows]

    assert ids(order_by='a"b') == [2, 1]
    assert ids(where=[{"column": 'a"b', "op": "<", "value": "2026-12-10"}]) == [2]
    assert ids(where=[{"column": "温度[%]", "op": ">", "value": 20261209}]) == [1]
    assert ids(where=[{"column": "n", "op": "==", "value": None}]) == [2]


def test_empty_view_can_be_asked():
    client = _app(
        MonitorConfig(views={"v": ViewDef(query="SELECT 1 AS a WHERE 1 = 0")})
    )
    query = {"where": [{"column": "a", "op": "==", "value": "x"}]}
    assert _read(client, kind="view", name="v", **query).rows == []
    counted = {**query, "aggregates": [{"fn": "count"}]}
    assert _read(client, kind="view", name="v", **counted).rows == [[0]]


def _view(sql: str, **options) -> TestClient:
    return _app(MonitorConfig(views={"v": ViewDef(query=sql, **options)}))


def test_numbers_kept_as_text_are_compared_as_numbers():
    client = _view("SELECT '9' AS t UNION ALL SELECT '10' UNION ALL SELECT '100.5'")
    over = {"where": [{"column": "t", "op": ">", "value": 50}]}
    assert _read(client, kind="view", name="v", **over).rows == [["100.5"]]
    top = {"aggregates": [{"fn": "max", "column": "t"}]}
    assert _read(client, kind="view", name="v", **top).rows == [[100.5]]


@pytest.mark.parametrize("code", ["007", "20261210x", "2026-W02", "2026-12"])
def test_codes_stay_text(code):
    client = _view(f"SELECT '{code}' AS t")
    grouped = {"group_by": [{"column": "t"}]}
    assert _read(client, kind="view", name="v", **grouped).rows == [[code, 1]]


def test_contains_looks_at_the_text_on_the_page():
    client = _view("SELECT '2026/12/9 8:00' AS t, '1.50' AS n")
    for column, value in (("t", "2026/12/9"), ("n", "50")):
        found = {"where": [{"column": column, "op": "contains", "value": value}]}
        assert _read(client, kind="view", name="v", **found).total == 1


def test_column_without_values_has_no_total():
    client = _view("SELECT NULL AS a")
    query = {"aggregates": [{"fn": "sum", "column": "a"}]}
    assert _read(client, kind="view", name="v", **query).rows == [[None]]


def test_total_too_large_to_compute_is_explained():
    client = _view(f"SELECT {2**62} AS a UNION ALL SELECT {2**62}")
    query = {"aggregates": [{"fn": "sum", "column": "a"}]}
    with pytest.raises(MonitorAppError, match="集計に失敗"):
        _read(client, kind="view", name="v", **query)


def test_columns_of_another_type_in_the_database_are_not_compared(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE m (id INTEGER PRIMARY KEY, n TEXT)")
        conn.executemany("INSERT INTO m VALUES (?, ?)", [(1, "9"), (2, "100")])
    conn.close()
    config = MonitorConfig(tables={"m": TableDef(columns={"id": "int", "n": "int"})})
    url = f"sqlite:///{path.as_posix()}"
    with TestClient(
        create_app(config, AppSettings(_env_file=None, database_url=url))
    ) as client:
        for query in (
            {"where": [{"column": "n", "op": ">", "value": 50}]},
            {"order_by": "n"},
            {"aggregates": [{"fn": "max", "column": "n"}]},
        ):
            with pytest.raises(ToolError, match=r"'n' は、config\.py では int"):
                _read(client, kind="table", name="m", **query)
        assert _read(client, kind="table", name="m", order_by="id").total == 2


def test_views_are_loaded_one_at_a_time(monkeypatch):
    client = _view("SELECT 1 AS a")
    monkeypatch.setattr(agent_tools, "READ_WAIT", 0.2)
    with data_query._loading, pytest.raises(MonitorAppError, match="応答がありません"):
        _read(client, kind="view", name="v")
    assert _read(client, kind="view", name="v").total == 1


def test_endless_table_read_gives_up(client, monkeypatch):
    monkeypatch.setattr(agent_tools, "READ_WAIT", 0.2)
    unlock = threading.Event()
    monkeypatch.setattr(data_query, "run", lambda *_: unlock.wait(30))
    try:
        with pytest.raises(MonitorAppError, match="応答がありません"):
            _read(client, kind="table", name="m")
    finally:
        unlock.set()


def test_long_lists_are_refused():
    where = [{"column": "id", "op": "in", "value": list(range(201))}]
    with pytest.raises(ValidationError):
        ReadDataArguments(kind="table", name="m", where=where)


def _ask(client, op, value, column="t"):
    """ビュー v の列を ``value`` と比べて、当てはまった値と注意書きを返す。"""
    where = [{"column": column, "op": op, "value": value}]
    found = _read(client, kind="view", name="v", columns=[column], where=where)
    return [row[0] for row in found.rows], found.notes


def _text_view(*values) -> TestClient:
    return _view(" UNION ALL ".join(f"SELECT '{value}' AS t" for value in values))


def test_long_numbers_are_matched_exactly(client):
    ids = [123456789012345678, 123456789012345679]
    client = _view(
        f"SELECT {ids[0]} AS n, '{ids[0]}' AS t UNION ALL SELECT {ids[1]}, '{ids[1]}'"
    )
    for value in (ids[0], str(ids[0])):
        assert _ask(client, "==", value, "n")[0] == [ids[0]]
        assert _ask(client, "==", value, "t")[0] == [str(ids[0])]
    assert _ask(client, "==", 2**63 - 2, "n")[0] == []


def test_texts_that_look_like_the_same_number_stay_apart():
    client = _text_view("1.1", "1.10", "1.9")
    assert _ask(client, "==", "1.1")[0] == ["1.1"]
    assert _ask(client, "in", ["1.10", "x"])[0] == ["1.10"]
    grouped = _read(client, kind="view", name="v", group_by=[{"column": "t"}])
    assert grouped.rows == [["1.1", 1], ["1.10", 1], ["1.9", 1]]


def test_blank_cells_do_not_make_numbers_text():
    client = _text_view("9", "100", "")
    assert _ask(client, ">", 50) == (["100"], [])
    top = {"aggregates": [{"fn": "max", "column": "t"}]}
    assert _read(client, kind="view", name="v", **top).rows == [[100]]


def test_mixed_columns_compare_numbers_and_say_what_was_left_out():
    client = _text_view("9", "100", "n/a")
    found, notes = _ask(client, ">", 50)
    assert found == ["100"]
    assert len(notes) == 1 and "1 個の値" in notes[0]
    with pytest.raises(ToolError, match="混ざっている"):
        query = {"aggregates": [{"fn": "sum", "column": "t"}]}
        _read(client, kind="view", name="v", **query)


@pytest.mark.parametrize(
    "query",
    [
        {"order_by": "t"},
        {"aggregates": [{"fn": "max", "column": "t"}]},
        {"where": [{"column": "t", "op": ">", "value": "50"}]},
        {"group_by": [{"column": "t"}], "order_by": "t"},
    ],
)
def test_answers_in_text_order_say_so(query):
    client = _text_view("9", "100", "n/a")
    assert "文字の順" in _read(client, kind="view", name="v", **query).notes[0]


def test_groups_of_numeric_text_say_their_order():
    query = {"group_by": [{"column": "t"}], "order_by": "t"}
    answer = _read(_text_view("9", "100"), kind="view", name="v", **query)
    assert answer.rows == [["100", 1], ["9", 1]] and "文字の順" in answer.notes[0]


@pytest.mark.parametrize("op", ["==", "!=", "<", "<=", ">", ">="])
@pytest.mark.parametrize(
    "sql",
    ["SELECT NULL AS t", "SELECT 1 AS t WHERE 1 = 0", "SELECT 'x' AS t WHERE 1 = 0"],
)
def test_empty_values_match_no_value(sql, op):
    for value in (5, "5", "x"):
        assert _ask(_view(sql), op, value)[0] == []


def test_numeric_column_declared_as_int_can_be_compared(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE m (id INTEGER PRIMARY KEY, n NUMERIC(10, 0))")
        conn.executemany("INSERT INTO m VALUES (?, ?)", [(1, 9), (2, 100)])
    conn.close()
    config = MonitorConfig(tables={"m": TableDef(columns={"id": "int", "n": "int"})})
    url = f"sqlite:///{path.as_posix()}"
    with TestClient(
        create_app(config, AppSettings(_env_file=None, database_url=url))
    ) as client:
        where = [{"column": "n", "op": ">", "value": 50}]
        assert _read(client, kind="table", name="m", where=where).rows == [[2, 100]]


def test_nineteen_digit_texts_match_a_number():
    client = _text_view("1234567890123456781", "1234567890123456782")
    assert _ask(client, "==", 1234567890123456781)[0] == ["1234567890123456781"]
    assert _ask(client, ">", 1234567890123456781)[0] == ["1234567890123456782"]


def test_two_text_columns_are_equal_as_text():
    client = _view("SELECT '1.1' AS a, '1.10' AS b UNION ALL SELECT '9', '9'")
    where = [{"column": "a", "op": "==", "other_column": "b"}]
    assert _read(client, kind="view", name="v", where=where).rows == [["9", "9"]]


def test_long_decimals_from_the_driver_are_kept_apart():
    ids = [Decimal("123456789012345671"), Decimal("123456789012345672")]
    rows = [{"a": value} for value in ids]

    def ask(**query):
        args = data_query.DataQuery(**query)
        return data_query.run_on_rows(["a"], rows, args, 1).rows

    assert ask(group_by=[{"column": "a"}]) == [(int(ids[0]), 1), (int(ids[1]), 1)]
    for value in (int(ids[1]), f"{ids[1]}.0000"):
        where = [{"column": "a", "op": "==", "value": value}]
        assert ask(where=where) == [(ids[1],)]


def test_text_is_not_compared_with_a_truth_value():
    with pytest.raises(ToolError, match="真偽値"):
        _ask(_text_view("true", "false"), "==", True)


def test_blank_cells_do_not_make_dates_text():
    client = _text_view("2026/12/9", "2026/10/1", "")
    assert _ask(client, ">", "2026-11-01") == (["2026/12/9"], [])


def test_alert_threshold_can_be_passed_for_a_bool_column():
    where = [{"column": "ok", "op": "==", "value": 0.0}]
    rows = [{"ok": True}, {"ok": False}]
    assert data_query.run_on_rows(
        ["ok"], rows, data_query.DataQuery(where=where), 1
    ).rows == [(False,)]
