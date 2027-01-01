"""``read_data`` の質問と答え。SQLite・PostgreSQL・MySQL の表と、ビューで同じになる。"""

from __future__ import annotations

from monitor_app import MonitorConfig, TableDef, ViewDef

CONFIG = MonitorConfig(
    tables={
        "m": TableDef(
            columns={
                "id": "int",
                "at": "datetime",
                "day": "date",
                "機械": "str",
                "temp": "float",
                "low": "float",
                "ng": "int",
                "ok": "bool",
                "備考": "str",
            }
        )
    },
    views={"m_view": ViewDef(query="SELECT * FROM m ORDER BY id")},
)

_COLUMNS = ("id", "at", "day", "機械", "temp", "low", "ng", "ok", "備考")
#: 備考。空欄は、空の文字の行も、NULL の行もある。
_NOTES = ("要確認", "", "", None, "10", "9")
ROWS = [
    dict(zip(_COLUMNS, (*row, note)))
    for note, row in zip(
        _NOTES,
        (
            (1, "2026-12-09 23:59:59", "2026-12-09", "M1", 70.5, 60, 1, True),
            (2, "2026-12-10 00:00:00", "2026-12-10", "M1", 80.5, 90, 2, False),
            (3, "2026-12-10 08:30:00", "2026-12-10", "M2", 60.0, 60, 0, True),
            (4, "2026-12-10 08:45:00.5", "2026-12-10", "M2", None, 60, 5, True),
            (5, "2026-12-11 08:00:00", "2026-12-11", "100%_A", 90.0, None, None, None),
            (6, None, None, None, 65.0, 70, 3, False),
        ),
    )
]


def _if(column, op, value):
    return {"column": column, "op": op, "value": value}


_IDS = {"columns": ["id"]}
#: (名前, read_data の引数, 行, total)
CASES = [
    ("all", _IDS, [[1], [2], [3], [4], [5], [6]], 6),
    ("page", {**_IDS, "limit": 2, "offset": 3}, [[4], [5]], 6),
    ("beyond", {**_IDS, "offset": 10**15}, [], 6),
    ("number", {**_IDS, "where": [_if("temp", ">", 80)]}, [[2], [5]], 2),
    ("fraction-on-int", {**_IDS, "where": [_if("ng", ">", 2.5)]}, [[4], [6]], 2),
    (
        "huge-on-int",
        {**_IDS, "where": [_if("ng", "<", 10**30)]},
        [[1], [2], [3], [4], [6]],
        5,
    ),
    ("number-as-text", {**_IDS, "where": [_if("temp", ">=", "90")]}, [[5]], 1),
    ("blank", {**_IDS, "where": [_if("備考", "==", None)]}, [[2], [3], [4]], 3),
    ("blank-text", {**_IDS, "where": [_if("備考", "==", "")]}, [[2], [3], [4]], 3),
    ("not-blank", {**_IDS, "where": [_if("備考", "!=", None)]}, [[1], [5], [6]], 3),
    ("blank-unequal", {**_IDS, "where": [_if("備考", "!=", "9")]}, [[1], [5]], 2),
    ("blank-count", {"aggregates": [{"fn": "count", "column": "備考"}]}, [[3]], 1),
    (
        "blank-group",
        {"group_by": [{"column": "備考"}], "where": [_if("id", "in", [1, 2, 3, 4])]},
        [["要確認", 1], [None, 3]],
        2,
    ),
    ("blank-order", {**_IDS, "order_by": "備考", "limit": 3}, [[5], [6], [1]], 6),
    ("blank-row", {"columns": ["備考"], "limit": 2}, [["要確認"], [""]], 6),
    ("long-id", {**_IDS, "where": [_if("ng", "==", "123456789012345678")]}, [], 0),
    ("text", {**_IDS, "where": [_if("機械", "==", "M2")]}, [[3], [4]], 2),
    ("not-equal", {**_IDS, "where": [_if("機械", "!=", "M2")]}, [[1], [2], [5]], 3),
    (
        "in",
        {**_IDS, "where": [_if("機械", "in", ["M2", "100%_A"])]},
        [[3], [4], [5]],
        3,
    ),
    ("in-nothing", {**_IDS, "where": [_if("id", "in", [])]}, [], 0),
    (
        "contains",
        {**_IDS, "where": [_if("機械", "contains", "m")]},
        [[1], [2], [3], [4]],
        4,
    ),
    (
        "contains-literally",
        {**_IDS, "where": [_if("機械", "contains", "%_")]},
        [[5]],
        1,
    ),
    ("quote", {**_IDS, "where": [_if("機械", "==", "' OR '1'='1")]}, [], 0),
    ("backslash", {**_IDS, "where": [_if("機械", "contains", "\\")]}, [], 0),
    ("null", {**_IDS, "where": [_if("機械", "==", None)]}, [[6]], 1),
    (
        "not-null",
        {**_IDS, "where": [_if("temp", "!=", None)]},
        [[1], [2], [3], [5], [6]],
        5,
    ),
    (
        "one-day",
        {
            **_IDS,
            "where": [_if("at", ">=", "2026-12-10"), _if("at", "<", "2026-12-11")],
        },
        [[2], [3], [4]],
        3,
    ),
    ("minute", {**_IDS, "where": [_if("at", "==", "2026-12-10T08:30")]}, [[3]], 1),
    ("date", {**_IDS, "where": [_if("day", "==", "2026/12/10")]}, [[2], [3], [4]], 3),
    (
        "other-column",
        {**_IDS, "where": [{"column": "temp", "op": "<", "other_column": "low"}]},
        [[2], [6]],
        2,
    ),
    (
        "order",
        {"columns": ["id", "temp"], "order_by": "temp", "descending": True, "limit": 2},
        [[5, 90.0], [2, 80.5]],
        6,
    ),
    (
        "order-nulls-last",
        {**_IDS, "order_by": "temp"},
        [[3], [6], [1], [2], [5], [4]],
        6,
    ),
    (
        "ties",
        {**_IDS, "order_by": "day", "descending": True},
        [[5], [2], [3], [4], [1], [6]],
        6,
    ),
    (
        "null-group-last",
        {"columns": ["day"], "group_by": [{"column": "day"}]},
        [["2026-12-09", 1], ["2026-12-10", 3], ["2026-12-11", 1], [None, 1]],
        4,
    ),
    ("bool", {**_IDS, "where": [_if("ok", "==", True)]}, [[1], [3], [4]], 3),
    ("last-day", {"aggregates": [{"fn": "max", "column": "day"}]}, [["2026-12-11"]], 1),
    ("count", {"aggregates": [{"fn": "count"}]}, [[6]], 1),
    (
        "totals",
        {
            "aggregates": [
                {"fn": "count", "column": "temp"},
                {"fn": "sum", "column": "ng"},
                {"fn": "avg", "column": "ng"},
                {"fn": "min", "column": "temp"},
                {"fn": "max", "column": "機械"},
            ]
        },
        [[5, 11, 2.2, 60.0, "M2"]],
        1,
    ),
    (
        "nothing-matches",
        {
            "where": [_if("id", ">", 99)],
            "aggregates": [{"fn": "count"}, {"fn": "sum", "column": "ng"}],
        },
        [[0, None]],
        1,
    ),
    (
        "group",
        {
            "group_by": [{"column": "機械"}],
            "aggregates": [{"fn": "count"}, {"fn": "avg", "column": "temp"}],
            "where": [_if("機械", "!=", None)],
            "order_by": "avg(temp)",
            "descending": True,
        },
        [["100%_A", 1, 90.0], ["M1", 2, 75.5], ["M2", 2, 60.0]],
        3,
    ),
    (
        "group-without-aggregates-counts",
        {
            "group_by": [{"column": "ok"}],
            "order_by": "count",
            "descending": True,
            "limit": 1,
        },
        [[True, 3]],
        3,
    ),
    (
        "by-day",
        {
            "group_by": [{"column": "at", "period": "day"}],
            "aggregates": [{"fn": "sum", "column": "ng"}],
            "where": [_if("at", "!=", None)],
        },
        [["2026-12-09", 1], ["2026-12-10", 7], ["2026-12-11", None]],
        3,
    ),
    (
        "by-hour-and-machine",
        {
            "group_by": [{"column": "at", "period": "hour"}, {"column": "機械"}],
            "where": [_if("day", "==", "2026-12-10")],
        },
        [["2026-12-10 00", "M1", 1], ["2026-12-10 08", "M2", 2]],
        2,
    ),
    (
        "date-by-month",
        {
            "group_by": [{"column": "day", "period": "month"}],
            "where": [_if("day", "!=", None)],
        },
        [["2026-12", 5]],
        1,
    ),
]
