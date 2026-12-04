"""REST API のテスト。"""

import pytest
from fastapi.testclient import TestClient

from monitor_app import MonitorConfig, TableDef
from monitor_app.main import create_app
from monitor_app.settings.runtime import AppSettings

#: SQLite の整数(64 ビット)に入らない値。
HUGE = 2**70


class TestSchema:
    def test_schema_lists_tables(self, client):
        data = client.get("/api/schema").json()
        assert set(data["tables"]) == {"users", "products", "orders"}
        assert data["tables"]["orders"]["foreign_keys"]["user_id"] == "users.id"

    def test_health(self, client):
        # 本文には version・database・tasks も加わった(キーの追加は契約上の互換)。
        assert client.get("/api/health").json()["status"] == "ok"


class TestRead:
    def test_list_users(self, client):
        data = client.get("/api/tables/users").json()
        assert data["count"] == 5
        assert data["columns"] == ["id", "name", "email"]

    def test_get_one(self, client):
        data = client.get("/api/tables/users/1").json()
        assert data["data"]["name"] == "John Doe"

    def test_get_missing_record(self, client):
        assert client.get("/api/tables/users/999").status_code == 404

    def test_missing_table(self, client):
        res = client.get("/api/tables/ghost")
        assert res.status_code == 404
        assert res.json()["detail"]["code"] == "TABLE_NOT_FOUND"


class TestWrite:
    def test_create_filters_unknown_columns(self, client):
        res = client.post(
            "/api/tables/products", json={"name": "Date", "price": "9.5", "junk": "x"}
        )
        assert res.status_code == 201
        body = res.json()["data"]
        assert body["name"] == "Date"
        assert body["price"] == 9.5
        assert "junk" not in body

    def test_create_rejects_empty_payload(self, client):
        assert client.post("/api/tables/users", json={"junk": 1}).status_code == 422

    def test_create_assigns_a_new_number_to_an_integer_key(self, client):
        res = client.post(
            "/api/tables/products", json={"id": 1, "name": "Date", "price": 1}
        )
        assert res.status_code == 201
        new_id = res.json()["data"]["id"]
        assert new_id != 1
        assert client.get(f"/api/tables/products/{new_id}").json()["data"]["name"] == (
            "Date"
        )
        assert client.get("/api/tables/products/1").json()["data"]["name"] != "Date"

    def test_update(self, client):
        res = client.put("/api/tables/products/1", json={"price": 1234})
        assert res.json()["data"]["price"] == 1234.0

    def test_update_missing(self, client):
        assert (
            client.put("/api/tables/products/999", json={"price": 1}).status_code == 404
        )

    def test_delete(self, client):
        assert client.delete("/api/tables/products/1").status_code == 200
        assert client.get("/api/tables/products/1").status_code == 404

    def test_delete_missing(self, client):
        assert client.delete("/api/tables/products/999").status_code == 404


class TestIntegerOutOfRange:
    """SQLite の整数に入らない値は、ほかの入らない値と同じ形の 422 / 404 で断る。"""

    @pytest.fixture
    def api(self, app) -> TestClient:
        return TestClient(app, raise_server_exceptions=False)

    @staticmethod
    def _assert_invalid(res, column: str) -> None:
        assert res.status_code == 422, res.text
        detail = res.json()["detail"]
        assert set(detail) == {"code", "message"}
        assert detail["code"] == "INVALID_PAYLOAD"
        assert f"列 {column} の値 {HUGE}" in detail["message"]

    @pytest.mark.parametrize("value", [HUGE, str(HUGE)], ids=["number", "form text"])
    def test_create(self, api, value):
        res = api.post(
            "/api/tables/orders", json={"user_id": value, "product_id": 1, "amount": 1}
        )
        self._assert_invalid(res, "user_id")
        assert api.get("/api/tables/orders").json()["count"] == 5

    def test_update(self, api):
        res = api.put("/api/tables/orders/1", json={"user_id": HUGE})
        self._assert_invalid(res, "user_id")
        assert api.get("/api/tables/orders/1").json()["data"]["user_id"] == 1

    def test_ingest(self, api):
        res = api.post(
            "/api/ingest/users", json=[{"id": 6, "name": "ok"}, {"id": HUGE}]
        )
        self._assert_invalid(res, "id")
        assert api.get("/api/tables/users").json()["count"] == 5

    @pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
    def test_a_record_id_out_of_range_is_not_found(self, api, method):
        body = {"name": "x"} if method == "PUT" else None
        res = api.request(method, f"/api/tables/users/{HUGE}", json=body)
        assert res.status_code == 404, res.text
        detail = res.json()["detail"]
        assert set(detail) == {"code", "message"}
        assert detail["code"] == "RECORD_NOT_FOUND"

    def test_the_largest_and_smallest_integers_are_stored(self, api):
        rows = [{"id": 2**63 - 1, "name": "max"}, {"id": -(2**63), "name": "min"}]
        assert api.post("/api/ingest/users", json=rows).status_code == 200
        for row in rows:
            res = api.get(f"/api/tables/users/{row['id']}")
            assert res.status_code == 200, res.text
            assert res.json()["data"]["name"] == row["name"]


class TestViews:
    def test_view_returns_joined_data(self, client):
        data = client.get("/api/views/orders_summary").json()
        assert data["columns"] == ["id", "user", "amount"]
        assert len(data["data"]) == 5
        assert data["data"][0]["user"] == "John Doe"

    def test_missing_view(self, client):
        res = client.get("/api/views/ghost")
        assert res.status_code == 404
        assert res.json()["detail"]["code"] == "VIEW_NOT_FOUND"


class TestOpenAPI:
    def test_docs_available(self, client):
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").status_code == 200


class TestCreateWithKeyFromClient:
    """主キーを自動で採番しない表(整数でない主キー・外部キーの主キー)への追加。"""

    @pytest.fixture
    def kclient(self) -> TestClient:
        config = MonitorConfig(
            tables={
                "products": TableDef(columns={"id": "int", "name": "str"}),
                "locations": TableDef(
                    columns={"code": "str", "zone": "str"}, primary_key="code"
                ),
                "daily": TableDef(
                    columns={"day": "date", "qty": "int"}, primary_key="day"
                ),
                "product_notes": TableDef(
                    columns={"product_id": "int", "note": "str"},
                    primary_key="product_id",
                    foreign_keys={"product_id": "products.id"},
                ),
            }
        )
        settings = AppSettings(database_url="sqlite:///:memory:", audit_enabled=True)
        return TestClient(create_app(config, settings))

    def test_text_key_is_the_one_sent(self, kclient):
        res = kclient.post(
            "/api/tables/locations", json={"code": "A-01", "zone": "常温"}
        )
        assert res.status_code == 201
        assert res.json()["data"] == {"code": "A-01", "zone": "常温"}
        row = kclient.get("/api/tables/locations/A-01").json()["data"]
        assert row == {"code": "A-01", "zone": "常温"}

    def test_date_key_is_the_one_sent(self, kclient):
        res = kclient.post("/api/tables/daily", json={"day": "2026-12-01", "qty": 3})
        assert res.status_code == 201
        assert kclient.get("/api/tables/daily/2026-12-01").json()["data"]["qty"] == 3

    def test_integer_key_that_is_a_foreign_key_is_the_one_sent(self, kclient):
        kclient.post("/api/tables/products", json={"name": "a"})
        product_id = kclient.post("/api/tables/products", json={"name": "b"}).json()[
            "data"
        ]["id"]
        res = kclient.post(
            "/api/tables/product_notes", json={"product_id": product_id, "note": "n"}
        )
        assert res.status_code == 201
        assert res.json()["data"] == {"product_id": product_id, "note": "n"}
        note = kclient.get(f"/api/tables/product_notes/{product_id}").json()["data"]
        assert note["note"] == "n"

    @pytest.mark.parametrize(
        "body",
        [
            {"zone": "常温"},
            {"code": "", "zone": "常温"},
            {"code": "  ", "zone": "常温"},
        ],
    )
    def test_missing_key_is_an_invalid_payload_naming_the_column(self, kclient, body):
        res = kclient.post("/api/tables/locations", json=body)
        assert res.status_code == 422
        assert res.json()["detail"]["code"] == "INVALID_PAYLOAD"
        assert "code" in res.json()["detail"]["message"]
        assert kclient.get("/api/tables/locations").json()["count"] == 0

    def test_duplicate_key_is_a_conflict_and_keeps_the_first_row(self, kclient):
        kclient.post("/api/tables/locations", json={"code": "A-01", "zone": "常温"})
        res = kclient.post(
            "/api/tables/locations", json={"code": "A-01", "zone": "冷凍"}
        )
        assert res.status_code == 409
        assert res.json()["detail"]["code"] == "CONFLICT"
        row = kclient.get("/api/tables/locations/A-01").json()["data"]
        assert row["zone"] == "常温"

    def test_update_keeps_the_key_of_the_url(self, kclient):
        kclient.post("/api/tables/locations", json={"code": "A-01", "zone": "常温"})
        res = kclient.put(
            "/api/tables/locations/A-01", json={"code": "B-02", "zone": "冷凍"}
        )
        assert res.status_code == 200
        assert res.json()["data"] == {"code": "A-01", "zone": "冷凍"}
        assert kclient.get("/api/tables/locations/B-02").status_code == 404

    def test_create_is_audited_with_the_sent_key(self, kclient):
        kclient.post("/api/tables/locations", json={"code": "A-01", "zone": "常温"})
        entries = kclient.get("/api/audit").json()["entries"]
        assert [(e["table_name"], e["record_id"], e["action"]) for e in entries] == [
            ("locations", "A-01", "create")
        ]
        assert entries[0]["after"] == {"code": "A-01", "zone": "常温"}
