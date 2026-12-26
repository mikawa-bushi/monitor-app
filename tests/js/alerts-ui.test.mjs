// アラートの行(alerts-ui.js)の単体テスト。読み上げ(ライブリージョン)の動きと見た目は
// tests/e2e/test_browser_ui.py が実際のブラウザで確かめる。
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { FakeElement, fakeDocument, run } from "./fakes.mjs";

function load() {
  const notified = [];
  function Notification(title, options) {
    notified.push(options.body);
  }
  Notification.permission = "granted";
  const window = { Notification };
  const context = vm.createContext({ window, document: fakeDocument(), Notification });
  run("core.js", context);
  run("alerts-ui.js", context);
  const banner = new FakeElement("div");
  return { MonitorAlerts: window.MonitorAlerts, banner, notified };
}

function alert(level, message, extra = {}) {
  return { view: "stock", view_title: "在庫", column: "qty", level, message, count: 3, ...extra };
}

const texts = (root, selector) => root.querySelectorAll(selector).map((el) => el.textContent);

test("重い順に並べ(同じ重さは届いた順)、重大さを言葉と絵で示す", () => {
  const { MonitorAlerts, banner } = load();
  MonitorAlerts.create(banner).update([
    alert("info", "a"),
    alert("warning", "b"),
    alert("critical", "c"),
    alert("warning", "d"),
  ]);
  assert.deepEqual(texts(banner, ".alert-level"), ["重大", "注意", "注意", "お知らせ"]);
  assert.deepEqual(texts(banner, ".alert-text"), ["c 3 件", "b 3 件", "d 3 件", "a 3 件"]);
  assert.deepEqual(
    banner.querySelectorAll("use").map((use) => use.getAttribute("href")),
    ["#i-critical", "#i-warning", "#i-warning", "#i-info"]
  );
});

test("5 行までは全部出し、6 行目からは「ほか N 件を見る」にたたむ", () => {
  const { MonitorAlerts, banner } = load();
  const ui = MonitorAlerts.create(banner);
  const alerts = ["a", "b", "c", "d", "e", "f"].map((m) => alert("warning", m));

  ui.update(alerts.slice(0, 5));
  assert.equal(banner.querySelectorAll(".alert-item").length, 5);
  assert.equal(banner.querySelector("details"), null);

  ui.update([...alerts, alert("critical", "g")]);
  const more = banner.querySelector("details");
  assert.equal(more.querySelector("summary").textContent, "ほか 2 件を見る");
  assert.deepEqual(texts(more, ".alert-text"), ["e 3 件", "f 3 件"]);

  more.open = true; // 開いて読んでいる間に件数が変わっても、閉じない
  ui.update(alerts.map((a) => ({ ...a, count: 4 })));
  assert.equal(banner.querySelector("details").open, true);
});

test("もとの画面へのリンクを付ける。いま開いている画面の行には付けない", () => {
  const { MonitorAlerts, banner } = load();
  const alerts = [alert("warning", "a"), alert("warning", "b", { view: "棚/A", view_title: "棚" })];

  MonitorAlerts.create(banner).update(alerts);
  assert.deepEqual(
    banner.querySelectorAll("a").map((a) => [a.textContent, a.href]),
    [
      ["在庫", "/table/stock"],
      ["棚", "/table/%E6%A3%9A%2FA"],
    ]
  );

  MonitorAlerts.create(banner, { view: "stock" }).update(alerts);
  assert.deepEqual(texts(banner, ".alert-source"), ["棚"]);
});

test("大型表示では、画面の名前をリンクにせずに書く", () => {
  const { MonitorAlerts, banner } = load();
  MonitorAlerts.create(banner, { links: false }).update([alert("critical", "a")]);
  assert.equal(banner.querySelector("a"), null);
  assert.deepEqual(texts(banner, ".alert-source"), ["在庫"]);
});

test("文や名前に入った HTML は、文字のまま出す", () => {
  const { MonitorAlerts, banner } = load();
  const html = "<img src=x onerror=alert(1)>";
  MonitorAlerts.create(banner).update([alert("warning", html, { view_title: html })]);
  assert.deepEqual(texts(banner, ".alert-text"), [html + " 3 件"]);
  assert.deepEqual(texts(banner, ".alert-source"), [html]);
  assert.equal(banner.querySelector("img"), null);
});

test("ブラウザ通知は、開いた後に増えたアラートの文だけを送る", () => {
  const { MonitorAlerts, banner, notified } = load();
  const ui = MonitorAlerts.create(banner);
  ui.update([alert("critical", "前からある")]);
  assert.deepEqual(notified, []);

  ui.update([alert("critical", "前からある", { count: 9 }), alert("warning", "増えた")]);
  assert.deepEqual(notified, ["増えた"]);

  ui.update([alert("critical", "前からある")]);
  assert.deepEqual(notified, ["増えた"]);
});

test("同じ列・同じ文でも、重さの違うアラートが増えたら通知する", () => {
  const { MonitorAlerts, banner, notified } = load();
  const ui = MonitorAlerts.create(banner);
  ui.update([alert("warning", "温度が高い")]);
  ui.update([alert("warning", "温度が高い"), alert("critical", "温度が高い")]);
  assert.deepEqual(notified, ["温度が高い"]);
});
