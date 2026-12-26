"""v2.1 機能拡張(製造現場向け)のテスト。"""

from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from monitor_app import (
    AlertRule,
    ChartDef,
    FormDef,
    KioskConfig,
    KpiCard,
    MonitorConfig,
    TableDef,
    ViewDef,
)
from monitor_app.main import create_app
from monitor_app.services.alert_service import AlertEngine
from monitor_app.services.importer import CsvImporter
from monitor_app.settings.runtime import AppSettings

SCAFFOLD_CSV = Path(__file__).parent.parent / "monitor_app" / "scaffold" / "csv"


@pytest.fixture
def feature_config() -> MonitorConfig:
    return MonitorConfig(
        tables={
            "products": TableDef(columns=["id", "name", "price"], primary_key="id"),
            "defects": TableDef(
                columns={"id": "int", "line": "str", "code": "str", "qty": "int"},
                primary_key="id",
                form=FormDef(
                    labels={"line": "ライン"},
                    choices={"code": ["キズ", "汚れ"]},
                    submit_label="記録",
                ),
            ),
        },
        views={
            "products_view": ViewDef(
                query="SELECT id, name, price FROM products",
                title="商品",
                labels={"name": "商品名", "price": "単価 (円)"},
                chart=ChartDef(type="line", x="name", y="price", ucl=5000),
            ),
        },
        alerts=[
            AlertRule(
                view="products_view",
                column="price",
                op=">",
                value=1000,
                level="critical",
                message="価格超過",
            )
        ],
        kpis={
            "count": KpiCard(
                title="商品数", query="SELECT COUNT(*) FROM products", target=3
            ),
        },
        kiosk=KioskConfig(views=["products_view"], rotate_seconds=10),
    )


@pytest.fixture
def fclient(feature_config) -> TestClient:
    app = create_app(
        feature_config,
        AppSettings(database_url="sqlite:///:memory:", audit_enabled=True),
    )
    CsvImporter(
        feature_config, app.state.registry, app.state.db, SCAFFOLD_CSV
    ).import_all()
    return TestClient(app)


# --- C 自動取り込み -------------------------------------------------------
class TestIngest:
    def test_single(self, fclient):
        res = fclient.post("/api/ingest/products", json={"name": "X", "price": "500"})
        assert res.json() == {"success": True, "inserted": 1}

    def test_bulk(self, fclient):
        res = fclient.post(
            "/api/ingest/products",
            json=[{"name": "Y", "price": 1}, {"name": "Z", "price": 2}],
        )
        assert res.json()["inserted"] == 2

    def test_unknown_table(self, fclient):
        assert fclient.post("/api/ingest/ghost", json={"x": 1}).status_code == 404


# --- A アラート -----------------------------------------------------------
class TestAlerts:
    def test_alert_in_view_payload(self, fclient):
        # scaffold の Apple=10000 > 1000 で発火する
        data = fclient.get("/api/views/products_view").json()
        assert any(a["message"] == "価格超過" for a in data["alerts"])

    def test_alerts_endpoint(self, fclient):
        fclient.get("/api/views/products_view")  # 評価を駆動
        alerts = fclient.get("/api/alerts").json()["alerts"]
        assert alerts and alerts[0]["level"] == "critical"

    def test_alerts_carry_the_title_of_their_view(self):
        """画面に出す名前。見出しの無いビューはビュー名で示す。"""
        cfg = MonitorConfig(
            tables={"readings": TableDef(columns={"id": "int", "temp": "float"})},
            views={
                "furnace": ViewDef(query="SELECT temp FROM readings", title="炉の温度"),
                "raw": ViewDef(query="SELECT temp FROM readings"),
            },
            alerts=[
                AlertRule(view=view, column="temp", op=">", value=80)
                for view in ("furnace", "raw")
            ],
        )
        client = TestClient(create_app(cfg, AppSettings(database_url="sqlite://")))
        client.post("/api/ingest/readings", json={"id": 1, "temp": 90})
        batch = client.get("/api/views/batch?names=furnace,raw").json()["views"]
        for alerts in (
            client.get("/api/alerts").json()["alerts"],
            batch["raw"]["alerts"],
        ):
            titles = {a["view"]: a["view_title"] for a in alerts}
            assert titles == {"furnace": "炉の温度", "raw": "raw"}

    def test_edge_detection(self):
        cfg = MonitorConfig(
            views={"v": ViewDef(query="SELECT 1")},
            alerts=[AlertRule(view="v", column="t", op=">", value=80)],
        )
        engine = AlertEngine(cfg, AppSettings())
        assert engine.evaluate_view("v", [{"t": 90}])[0].count == 1
        assert engine.evaluate_view("v", [{"t": 95}])  # まだ発火中
        assert engine.evaluate_view("v", [{"t": 50}]) == []  # 復帰
        assert engine.active_alerts() == []

    def test_scheduler_evaluates_without_viewer(self):
        # #13: 画面取得が無くてもバックグラウンド評価で発火する。
        from monitor_app.services.alert_scheduler import AlertScheduler

        cfg = MonitorConfig(
            views={"v": ViewDef(query="SELECT 1")},
            alerts=[AlertRule(view="v", column="t", op=">", value=80)],
        )
        engine = AlertEngine(cfg, AppSettings())

        class _StubViewService:
            def get_view(self, _name):
                return {"data": [{"t": 90}]}

        scheduler = AlertScheduler(engine, _StubViewService(), interval_seconds=1.0)
        assert engine.active_alerts() == []  # 誰もビューを開いていない
        scheduler.run_once()  # バックグラウンド評価
        alerts = engine.active_alerts()
        assert alerts and alerts[0]["level"] == "warning"


# --- E KPI / D チャート ---------------------------------------------------
class TestKpiChart:
    def test_kpis(self, fclient):
        kpis = fclient.get("/api/kpis").json()["kpis"]
        count = next(k for k in kpis if k["key"] == "count")
        assert count["value"] == 3.0 and count["status"] == "good"

    @pytest.mark.parametrize(("higher", "status"), [(True, "bad"), (False, "good")])
    def test_kpis_say_which_direction_is_good(self, higher, status):
        card = KpiCard(
            title="不良", query="SELECT 2", target=3, higher_is_better=higher
        )
        config = MonitorConfig(kpis={"defects": card})
        client = TestClient(create_app(config, AppSettings(database_url="sqlite://")))
        [kpi] = client.get("/api/kpis").json()["kpis"]
        assert (kpi["higher_is_better"], kpi["status"]) == (higher, status)

    @pytest.mark.parametrize(
        ("fmt", "target", "higher", "value", "written"),
        [
            # "75" と丸めると、目標 75 との関係が逆に見える
            ("{:.0f}", 75, True, "74.6", ("74.6", "75", "bad")),
            ("{:.0f}", 75, True, "74.996", ("74.996", "75", "bad")),
            ("{:.0f}", 75, False, "75.4", ("75.4", "75", "bad")),
            ("約 {:.0%}", 0.75, True, "0.746", ("約 74.6%", "約 75%", "bad")),
            # 丸めても、届いたかどうかは変わらない
            ("{:.0f}", 75, True, "75.3", ("75", "75", "good")),
            ("{:,.0f}", 1500000, False, "1234567", ("1,234,567", "1,500,000", "good")),
            # 目標の方が、書式より細かい
            ("{:.0f}", 98.5, True, "98.5", ("98.5", "98.5", "good")),
            # 計算の誤差だけの違い
            ("{:.0f}", 75, True, "74.99999999999999", ("75", "75", "good")),
            # 桁数の無い書式と、目標の無い KPI
            ("{}", 75, True, "74.6", ("74.6", "75.0", "bad")),
            ("{:.0f}", None, True, "74.6", ("75", None, "neutral")),
        ],
    )
    def test_number_and_target_are_written_to_match_the_status(
        self, fmt, target, higher, value, written
    ):
        card = KpiCard(
            title="保管率",
            query=f"SELECT {value}",
            target=target,
            higher_is_better=higher,
            format=fmt,
        )
        config = MonitorConfig(kpis={"usage": card})
        client = TestClient(create_app(config, AppSettings(database_url="sqlite://")))
        [kpi] = client.get("/api/kpis").json()["kpis"]
        assert (kpi["display"], kpi["target_display"], kpi["status"]) == written

    @pytest.mark.parametrize("value", ["9e999", "-9e999", "'NaN'"])
    def test_number_that_json_cannot_hold_is_a_missing_value(self, value):
        """これまでは、1 枚でもあると、全部のカードを取れなかった(HTTP 500)。"""
        cards = {
            "odd": KpiCard(title="平均", query=f"SELECT {value}", target=75),
            "good": KpiCard(title="件数", query="SELECT 3"),
        }
        config = MonitorConfig(kpis=cards)
        client = TestClient(create_app(config, AppSettings(database_url="sqlite://")))
        odd, good = client.get("/api/kpis").json()["kpis"]
        assert (odd["value"], odd["display"]) == (None, "—")
        assert (odd["status"], odd["failed"]) == ("neutral", False)
        assert good["value"] == 3

    def test_chart_embedded_in_page(self, fclient):
        html = fclient.get("/table/products_view").text
        assert 'id="chart"' in html and "chart-config" in html

    def test_view_payload_includes_column_labels(self, fclient):
        # テーブルヘッダーの単位付き見出し。labels 未設定の列はキーに現れない。
        data = fclient.get("/api/views/products_view").json()
        assert data["column_labels"] == {"name": "商品名", "price": "単価 (円)"}


# --- B Kiosk --------------------------------------------------------------
class TestKiosk:
    def test_kiosk_page(self, fclient):
        html = fclient.get("/kiosk").text
        assert 'id="kiosk-config"' in html and "products_view" in html
        assert 'data-theme="dark"' in html


# --- F フォーム -----------------------------------------------------------
class TestForm:
    def test_form_page(self, fclient):
        html = fclient.get("/form/defects").text
        assert "ライン" in html and "<select" in html  # choices → select
        assert '<option value="">選んでください</option>' in html
        assert 'href="/">← ダッシュボード</a>' in html

    def test_form_schema(self, fclient):
        # 数値列は number 入力になる
        html = fclient.get("/form/defects").text
        assert 'type="number"' in html

    def test_form_missing_table(self, fclient):
        assert fclient.get("/form/ghost").status_code == 404


class TestFormTitle:
    @pytest.fixture
    def client(self) -> TestClient:
        config = MonitorConfig(
            tables={
                "defects": TableDef(
                    columns=["id", "line"], form=FormDef(title="不良の記録")
                ),
                "checks": TableDef(columns=["id", "line"], form=FormDef()),
            }
        )
        settings = AppSettings(database_url="sqlite:///:memory:")
        return TestClient(create_app(config, settings))

    def test_title_names_the_form_page_and_the_top_page_link(self, client):
        assert "<h1>不良の記録</h1>" in client.get("/form/defects").text
        assert '<a href="/form/defects">不良の記録</a>' in client.get("/").text

    def test_without_title_the_form_is_named_after_the_table(self, client):
        assert "<h1>checks の入力</h1>" in client.get("/form/checks").text
        assert '<a href="/form/checks">checks の入力</a>' in client.get("/").text


class _FormFields(HTMLParser):
    """入力フォームの欄: name → (ラベルの文字, required か)。"""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.labels: dict[str, str] = {}
        self.fields: dict[str, tuple[str, bool]] = {}
        self._label_for: str | None = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "label":
            self._label_for = attr.get("for")
        elif tag in ("input", "select") and attr.get("name"):
            label = self.labels.get(f"f-{attr['name']}", "")
            self.fields[attr["name"]] = (label, "required" in attr)

    def handle_data(self, data):
        if self._label_for:
            self.labels[self._label_for] = self.labels.get(self._label_for, "") + data

    def handle_endtag(self, tag):
        if tag == "label":
            self._label_for = None


class TestFormKeyField:
    """主キーの欄は、主キーを自動で採番しない表のフォームにだけ出る。"""

    @pytest.fixture
    def client(self) -> TestClient:
        config = MonitorConfig(
            tables={
                "products": TableDef(columns={"id": "int", "name": "str"}),
                "listed_id": TableDef(
                    columns={"id": "int", "name": "str"},
                    form=FormDef(fields=["id", "name"]),
                ),
                "locations": TableDef(
                    columns={"zone": "str", "code": "str"},
                    primary_key="code",
                    form=FormDef(labels={"code": "棚番"}),
                ),
                "unlisted_code": TableDef(
                    columns={"code": "str", "zone": "str", "note": "str"},
                    primary_key="code",
                    form=FormDef(fields=["zone"]),
                ),
                "product_notes": TableDef(
                    columns={"product_id": "int", "note": "str"},
                    primary_key="product_id",
                    foreign_keys={"product_id": "products.id"},
                ),
            }
        )
        settings = AppSettings(database_url="sqlite:///:memory:")
        return TestClient(create_app(config, settings))

    def _fields(self, client, table) -> dict[str, tuple[str, bool]]:
        res = client.get(f"/form/{table}")
        assert res.status_code == 200
        return _FormFields(res.text).fields

    def test_auto_numbered_key_has_no_field(self, client):
        assert self._fields(client, "products") == {"name": ("name", False)}

    def test_auto_numbered_key_listed_in_fields_has_no_field(self, client):
        assert self._fields(client, "listed_id") == {"name": ("name", False)}

    def test_text_key_is_a_required_field_with_its_label(self, client):
        assert self._fields(client, "locations") == {
            "zone": ("zone", False),
            "code": ("棚番 必須", True),
        }

    def test_text_key_left_out_of_fields_comes_first(self, client):
        assert list(self._fields(client, "unlisted_code").items()) == [
            ("code", ("code 必須", True)),
            ("zone", ("zone", False)),
        ]

    def test_foreign_key_that_is_the_primary_key_is_a_required_field(self, client):
        assert self._fields(client, "product_notes") == {
            "product_id": ("product_id 必須", True),
            "note": ("note", False),
        }


# --- G 監査 / H エクスポート ----------------------------------------------
class TestAuditExport:
    def test_audit_records_writes(self, fclient):
        fclient.post("/api/tables/products", json={"name": "N", "price": 1})
        fclient.delete("/api/tables/products/2")
        entries = fclient.get("/api/audit").json()["entries"]
        actions = {e["action"] for e in entries}
        assert {"create", "delete"} <= actions

    def test_audit_disabled(self, feature_config):
        app = create_app(feature_config, AppSettings(database_url="sqlite:///:memory:"))
        assert TestClient(app).get("/api/audit").json() == {"entries": []}

    def test_export_csv(self, fclient):
        res = fclient.get("/api/views/products_view/export?format=csv")
        assert res.status_code == 200
        assert "attachment" in res.headers["content-disposition"]
        assert res.text.splitlines()[0] == "id,name,price"
