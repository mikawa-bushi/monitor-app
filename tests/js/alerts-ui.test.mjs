// アラートの行(alerts-ui.js)の単体テスト。読み上げ(ライブリージョン)の動きと見た目は
// tests/e2e/test_browser_ui.py が実際のブラウザで確かめる。
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { FakeElement, fakeClock, fakeDocument, flush, run } from "./fakes.mjs";

function load(globals = {}) {
  const notified = [];
  function Notification(title, options) {
    notified.push(title + ": " + options.body);
  }
  Notification.permission = "granted";
  const window = { Notification };
  const context = vm.createContext({ window, document: fakeDocument(), Notification, ...globals });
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

test("大型表示では、出しきれないアラートをたたまずに、重大さごとの件数を書く", () => {
  const { MonitorAlerts, banner } = load();
  let room = 9; // 画面に入る行の数
  const rows = () => banner.querySelectorAll(".alert-item").length;
  const rest = () => banner.querySelector(".alert-more")?.textContent;
  const ui = MonitorAlerts.create(banner, { links: false, isCrowded: () => rows() > room });
  const levels = ["critical", "critical", "critical", "critical", "warning", "warning", "info"];
  ui.update(levels.map((level, i) => alert(level, "m" + i)));
  assert.deepEqual([rows(), rest()], [5, "ほか 注意 1 件、お知らせ 1 件"]);
  assert.equal(banner.querySelector("details"), null);
  room = 3; // 画面が低くなった
  ui.fit();
  assert.deepEqual([rows(), rest()], [3, "ほか 重大 1 件、注意 2 件、お知らせ 1 件"]);
  assert.ok(banner.querySelector(".alert-more").classList.contains("level-critical"));
  room = 0; // いちばん重い 1 行は、いつも出す
  ui.fit();
  assert.deepEqual([rows(), rest()], [1, "ほか 重大 3 件、注意 2 件、お知らせ 1 件"]);
  room = 9;
  ui.fit();
  assert.deepEqual([rows(), rest()], [5, "ほか 注意 1 件、お知らせ 1 件"]);
  ui.update([alert("info", "m")]);
  assert.deepEqual([rows(), rest()], [1, undefined]);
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

test("ブラウザ通知は、開いた後に増えたアラートだけを、重大さと文で送る", () => {
  const { MonitorAlerts, banner, notified } = load();
  const ui = MonitorAlerts.create(banner);
  ui.update([alert("critical", "前からある")]);
  assert.deepEqual(notified, []);

  ui.update([alert("critical", "前からある", { count: 9 }), alert("warning", "増えた")]);
  assert.deepEqual(notified, ["注意: 増えた"]);

  ui.update([alert("critical", "前からある")]);
  assert.deepEqual(notified, ["注意: 増えた"]);
});

test("1 行にまとめる重大さは、最初の文と残りの件数を 1 行に出し、開くと 1 件ずつの行がある", () => {
  const { MonitorAlerts, banner } = load();
  const ui = MonitorAlerts.create(banner, { display: { warning: "summary" } });
  const alerts = [
    alert("warning", "a"),
    alert("info", "お知らせ"),
    alert("warning", "b", { view_title: "棚" }),
    alert("critical", "重大"),
    alert("warning", "c"),
  ];

  ui.update(alerts);
  const group = banner.querySelector("details");
  assert.deepEqual(texts(group.querySelector("summary"), ".alert-text"), ["a ほか 2 件"]);
  assert.deepEqual(texts(group.querySelector("ul"), ".alert-text"), ["a 3 件", "b 3 件", "c 3 件"]);
  assert.deepEqual(texts(group.querySelector("ul"), ".alert-source"), ["在庫", "棚", "在庫"]);
  // まとめた行も、重い順の中に並ぶ
  assert.deepEqual(
    banner.querySelector("ul").children.map((row) => row.querySelector(".alert-level").textContent),
    ["重大", "注意", "お知らせ"]
  );

  group.open = true; // 開いて読んでいる間に件数が変わっても、閉じない
  ui.update(alerts.map((a) => ({ ...a, count: 4 })));
  assert.equal(banner.querySelector("details").open, true);
});

test("まとめる重大さでも、1 件だけならその行をそのまま出す", () => {
  const { MonitorAlerts, banner } = load();
  MonitorAlerts.create(banner, { display: { warning: "summary" } }).update([alert("warning", "a")]);
  assert.equal(banner.querySelector("details"), null);
  assert.deepEqual(texts(banner, ".alert-text"), ["a 3 件"]);
});

test("まとめた行は、たたむときの 5 行のうちの 1 行に数え、たたんだ件数にはまとめた全部を数える", () => {
  const { MonitorAlerts, banner } = load();
  const criticals = ["a", "b", "c", "d", "e"].map((m) => alert("critical", m));
  const infos = ["x", "y", "z"].map((m) => alert("info", m));
  const ui = MonitorAlerts.create(banner, { display: { info: "summary" } });

  ui.update([...criticals.slice(0, 4), ...infos]);
  assert.equal(banner.querySelector(".alert-more"), null);

  ui.update([...criticals, ...infos]);
  assert.equal(banner.querySelector(".alert-more").querySelector("summary").textContent, "ほか 3 件を見る");
});

test("出さない重大さは、行にも通知にも出さず、その件数を返す", () => {
  const { MonitorAlerts, banner, notified } = load();
  const ui = MonitorAlerts.create(banner, { display: { warning: "off" } });
  assert.equal(ui.update([]), 0);
  assert.equal(ui.update([alert("warning", "a"), alert("warning", "b")]), 2);
  assert.equal(banner.querySelector("li"), null);
  assert.equal(banner.classList.contains("is-empty"), true);

  assert.equal(ui.update([alert("warning", "a"), alert("info", "c")]), 1);
  assert.deepEqual(texts(banner, ".alert-text"), ["c 3 件"]);
  assert.deepEqual(notified, ["お知らせ: c"]);
});

test("確認できないアラートがあることは、「注意」を出さない設定でも行に出し、通知はしない", () => {
  const { MonitorAlerts, banner, notified } = load();
  const ui = MonitorAlerts.create(banner, { display: { warning: "off" } });
  ui.update([]);
  const unchecked = alert("warning", "確認できない", { column: "" });
  assert.equal(ui.update([alert("warning", "a"), unchecked]), 1);
  assert.deepEqual(texts(banner, ".alert-text"), ["確認できない 3 件"]);
  assert.deepEqual(notified, []);
});

test("同じ列・同じ文でも、重さの違うアラートが増えたら通知する", () => {
  const { MonitorAlerts, banner, notified } = load();
  const ui = MonitorAlerts.create(banner);
  ui.update([alert("warning", "温度が高い")]);
  ui.update([alert("warning", "温度が高い"), alert("critical", "温度が高い")]);
  assert.deepEqual(notified, ["重大: 温度が高い"]);
});

test("取得を待つ間にデータと一緒に届いたアラートを、古い応答で上書きしない", async () => {
  const clock = fakeClock();
  const answers = [];
  const fetch = () =>
    new Promise((resolve) => {
      answers.push((alerts) =>
        resolve({ ok: true, headers: { get: () => null }, json: async () => ({ alerts }) })
      );
    });
  const { MonitorAlerts } = load({ fetch, ...clock });
  const shown = [];
  const feed = MonitorAlerts.watch((alerts) => shown.push(...alerts), 1000);
  feed.receive(["新しい"]);
  answers[0](["古い"]);
  await flush();
  assert.deepEqual(shown, ["新しい"]);

  await clock.advance(1000);
  answers[1](["次"]);
  await flush();
  assert.deepEqual(shown, ["新しい", "次"]);
});
