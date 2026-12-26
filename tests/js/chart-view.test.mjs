// グラフ(chart-view.js)の単体テスト。凡例・文・軸の文字を確かめる。線や棒が実際にどう描かれるかは
// tests/e2e/test_browser_ui.py が実際のブラウザで確かめる。
import assert from "node:assert/strict";
import test from "node:test";
import vm from "node:vm";

import { FakeElement, fakeClock, fakeDocument, run } from "./fakes.mjs";

const TODAY = new Date(2026, 11, 20, 9); // 2026-12-20 9:00

const rows = [
  { hour: "08:00", shipped: 120, received: 300 },
  { hour: "09:00", shipped: 180, received: 0 },
];

// カードの中に、系列が 2 つの折れ線グラフを作る(cfg で変える)
function open(cfg, opts) {
  const clock = fakeClock();
  class Now extends Date {
    constructor(...args) {
      super(...(args.length ? args : [TODAY.getTime() + clock.now()]));
    }
  }
  const drawn = {}; // Chart.js に渡した設定とデータ
  function Chart(canvas, config) {
    Object.assign(drawn, config);
    this.options = config.options;
    this.update = () => Object.assign(drawn, { data: this.data });
  }
  const window = {};
  const style = { fontFamily: "sans-serif", fontSize: "12px", getPropertyValue: (name) => name };
  const context = {
    window,
    document: fakeDocument(),
    Chart,
    getComputedStyle: () => style,
    Date: Now,
    setInterval: clock.setInterval,
  };
  run("chart-view.js", vm.createContext(context));
  const card = new FakeElement("div");
  const config = { type: "line", x: "hour", y: ["shipped", "received"], ...cfg };
  return { ...window.MonitorChart.create(card, config, opts), card, drawn, clock };
}

const legend = (card) => card.querySelectorAll("button").map((button) => button.textContent);
const hidden = (drawn) => Array.from(drawn.data.datasets, (line) => line.hidden);

// カードに見えているもの(文か「グラフ」のどちらか一方)
function seen(card) {
  const message = card.querySelector(".chart-message");
  assert.equal(card.querySelector(".chart-plot").hidden, !message.hidden);
  return message.hidden ? "グラフ" : message.textContent;
}

test("凡例に、系列の見出し(無ければ列名)と、上限・下限・目標の値を並べる", () => {
  const { card, update } = open({ ucl: 1234.5, lcl: 0, target: 75 });
  update({ data: rows, column_labels: { shipped: "出荷(個)" } });
  assert.deepEqual(legend(card), ["出荷(個)", "received", "上限 1,234.5", "下限 0", "目標 75"]);
});

test("横軸の名前は、x_label、列の見出し、列名の順に、あるものを使う", () => {
  function title(cfg, column_labels) {
    const { drawn, update } = open(cfg);
    update({ data: rows, column_labels });
    return drawn.options.scales.x.title.text;
  }
  assert.equal(title({ x_label: "時刻" }, { hour: "時間帯" }), "時刻");
  assert.equal(title({}, { hour: "時間帯" }), "時間帯");
  assert.equal(title({}, {}), "hour");
});

test("見分ける線が 1 つだけなら、凡例を出さない", () => {
  const { card, update } = open({ y: "shipped" });
  update({ data: rows });
  assert.deepEqual(legend(card), []);
});

test("凡例を押して消した線は、次のデータが届いても消えたまま", () => {
  const { card, drawn, update } = open();
  update({ data: rows });
  const received = card.querySelectorAll("button")[1];

  received.click();
  update({ data: rows });
  assert.equal(received.getAttribute("aria-pressed"), "false");
  assert.deepEqual(hidden(drawn), [false, true]);
  assert.deepEqual(legend(card), ["shipped", "received"]);

  received.click();
  assert.equal(received.getAttribute("aria-pressed"), "true");
  assert.deepEqual(hidden(drawn), [false, false]);
});

test("描くデータが無ければ、グラフの代わりに理由を出す", () => {
  const { card, update, fail } = open();
  assert.equal(seen(card), "読み込み中");
  update({ data: [] });
  assert.equal(seen(card), "データがありません");
  update({ data: rows });
  assert.equal(seen(card), "グラフ");
  fail();
  assert.equal(seen(card), "データを取得できません");
  update({ data: rows });
  assert.equal(seen(card), "グラフ");
  update({ data: [{ hour: "08:00", shipped: null, received: null }] });
  assert.equal(seen(card), "データがありません");
});

test("軸の日付と日時は、見分けられる範囲で短くする。ほかの文字は変えない", () => {
  function axis(labels) {
    const { drawn, update } = open({ y: "shipped" });
    update({ data: labels.map((hour) => ({ hour, shipped: 1 })) });
    return labels.map((_, i) => drawn.options.scales.x.ticks.callback(i));
  }
  const cases = {
    日付: [["2026-12-19", "2026-12-20"], ["12/19", "12/20"]],
    年が違う日付: [["2025-12-31", "2026-01-01"], ["2025/12/31", "2026/01/01"]],
    どれも去年の日付: [["2025-12-19", "2025-12-20"], ["2025/12/19", "2025/12/20"]],
    "24 時間までの日時": [["2026-12-19 08:05:00", "2026-12-20T08:05"], ["08:05", "08:05"]],
    "24 時間より長い日時": [["2026-12-19 08:05:00", "2026-12-20 08:06:00"], ["12/19 08:05", "12/20 08:06"]],
    今日のものが無い日時: [["2026-12-19 08:05:00", "2026-12-19 09:05:00"], ["12/19 08:05", "12/19 09:05"]],
    去年の今日の日時: [["2025-12-20 08:05:00"], ["2025/12/20 08:05"]],
    "どれも 0 時の日時": [["2026-12-19 00:00:00", "2026-12-20 00:00:00"], ["12/19", "12/20"]],
    日付と日時: [["2026-12-20", "2026-12-20 06:00:00"], ["00:00", "06:00"]],
    日付でないもの: [["A-01", "2026-12", "2026-12-19-3", "08:00", 7, null], ["A-01", "2026-12", "2026-12-19-3", "08:00", 7, null]],
    日付と文字: [["2026-12-19", "合計"], ["12/19", "合計"]],
  };
  for (const [name, [labels, expected]] of Object.entries(cases)) {
    assert.deepEqual(axis(labels), expected, name);
  }
});

test("日付が変わったら、データが同じでも、軸に日付を書き足して描き直す", async () => {
  const { drawn, update, clock } = open({ y: "shipped" });
  await clock.advance(60000); // まだデータが無い
  update({ data: [{ hour: "2026-12-20 08:05:00", shipped: 1 }] });
  const first = drawn.data;
  const tick = () => drawn.options.scales.x.ticks.callback(0);
  await clock.advance(60 * 60000);
  assert.deepEqual([tick(), drawn.data === first], ["08:05", true]);
  await clock.advance(15 * 60 * 60000); // 翌日の 1 時
  assert.deepEqual([tick(), drawn.data === first], ["12/20 08:05", false]);
});

test("点を省くカードでも、前後に値が無くて線にならない点は描く", () => {
  const { drawn, update } = open({ y: "shipped" }, { compact: true });
  update({ data: [5, null, 6, 7].map((shipped) => ({ hour: "", shipped })) });
  const [line] = drawn.data.datasets;
  assert.deepEqual(
    line.data.map((value, i) => value !== null && line.pointRadius[i] > 0),
    [true, false, false, false]
  );
});

test("上限・下限を外れた点は赤くする", () => {
  const { drawn, update } = open({ y: "shipped", ucl: 150, lcl: 100 });
  update({ data: [90, 100, 150, 180].map((shipped) => ({ hour: "", shipped })) });
  assert.deepEqual(Array.from(drawn.data.datasets[0].pointBackgroundColor), [
    "--critical",
    "--series-1",
    "--series-1",
    "--critical",
  ]);
});
